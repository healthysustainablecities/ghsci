"""``/api/v1/projects`` endpoints.

- ``PUT  /api/v1/projects/{project_id}/draft`` — autosave the partial
  work-in-progress config (permissive; validated only at apply).
- ``GET  /api/v1/projects/{project_id}/snapshots`` — cursor-paged list,
  newest-first.
- ``GET  /api/v1/projects/{project_id}/snapshots/{snapshot_id}`` —
  single snapshot detail.

Per ``12_ORCHESTRATION.md`` "API surface": apply is project-level
idempotent — a second POST while one is in-flight returns the
existing run rather than starting a new one.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ghsci.api.analysis_state import AnalysisStatus
from ghsci.api.auth_dependencies import request_identity
from ghsci.api.deletion_service import service_for_app
from ghsci.api.dependencies import (
    AnalysisStateDep,
    DbGateDep,
    GtfsLinkKeysDep,
    ProjectConfigRepoDep,
    require_project,
)
from ghsci.api.errors import (
    DraftNotFoundError,
    GtfsLinkKeyUnkept,
    ProjectIdTakenError,
    ProtectedProjectError,
)
from ghsci.api.maintenance_service import (
    CuratedIntegrityAudit,
    audit_curated_integrity,
    repair_curated_integrity,
    reset_project_data,
)
from ghsci.api.openapi import content, problem_responses
from ghsci.api.pagination import (
    DEFAULT_PAGE_SIZE,
    PageEnvelope,
    PageSize,
    PageToken,
    decode_cursor,
    encode_cursor,
    link_next,
)
from ghsci.api.project_db import assert_not_busy
from ghsci.api.routes.project_deletions import (
    ProjectDeletionOut,
    project_deletion_out,
)
from ghsci.launch.gtfs_link_keys import GtfsLinkKeys, LinkKeysNotKept
from ghsci.settings.examples import is_builtin_fixture
from ghsci.settings.serialization import project_config_json_to_yaml
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    ProjectConfigRepository,
    ProjectRecord,
    UnknownProjectError,
    UnknownSnapshotError,
)
from ghsci.storage.sqlite.repositories.region_thumbnail import RegionThumbnail

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

# One shared ownership guard for this router's {project_id} routes (§5.1).
# read/write is the same owner-only rule today; attached per-route because
# GET /projects (the list) is authenticated-not-owned. Owner-scoped listing
# and the create path live in the route bodies below.
_OWN = Depends(require_project("write"))


class ProjectSummary(BaseModel):
    """A project's identity row: both the ``GET /api/v1/projects`` list item
    (web selector) and the ``save_draft`` response — the same four identity
    fields."""

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    codename: str
    name: str
    created_at: datetime
    #: Which template this project came from, or None if it was created blank.
    #: The picker needs it to show "Open your copy" instead of offering a second
    #: one; without it the catalog cannot tell that the project sitting directly
    #: above it IS the template's instance.
    origin_template_id: str | None = None

    @classmethod
    def from_record(cls, record: ProjectRecord) -> ProjectSummary:
        return cls(
            project_id=record.id,
            codename=record.codename,
            name=record.name,
            created_at=record.created_at,
            origin_template_id=record.origin_template_id,
        )


class DraftBody(BaseModel):
    """Permissive validation for ``PUT …/draft``. The draft is a
    work-in-progress, possibly-incomplete config (see
    ``04_CONFIGURATION_MANAGEMENT.md`` "Draft vs snapshot"), so the
    only hard requirement is the identity needed for the ``projects``
    row; every other section is optional and passes through via
    ``extra="allow"``. Full ``ProjectConfig`` validation is deferred
    to apply."""

    model_config = ConfigDict(extra="allow")

    name: str = Field(min_length=1)
    codename: str = Field(min_length=1)

    @model_validator(mode="after")
    def _gtfs_links_can_be_fetched(self) -> DraftBody:
        """The one section checked on save: a pasted GTFS link. One the fetcher
        would refuse (not https, a name and password in it) is never stored, so
        it never reaches the draft's citations, a run's lineage or a log."""
        from ghsci.loaders.builtins._gtfs_fetch import GtfsFetchSpec

        sources = (self.model_extra or {}).get("sources")
        entries = sources.get("gtfs") if isinstance(sources, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            params = entry.get("params") if isinstance(entry, dict) else None
            fetch = params.get("fetch") if isinstance(params, dict) else None
            if isinstance(fetch, dict) and fetch.get("provider") == "url":
                GtfsFetchSpec.model_validate(fetch)
        return self


@router.get("", status_code=status.HTTP_200_OK)
async def list_projects(
    request: Request, repo: ProjectConfigRepoDep, gate: DbGateDep
) -> list[ProjectSummary]:
    """The caller's projects, newest-first — powers the web project selector.

    In enforced mode the query is owner-scoped in storage (§5.1), so another
    user's projects never reach this handler. In ``disabled`` mode there is
    no identity and the legacy full list is returned."""

    identity = request_identity(request)

    def _list() -> list[ProjectSummary]:
        return [ProjectSummary.from_record(r) for r in _listed(repo, identity)]

    return await gate.run(_list, label="projects:list")


class ProjectCard(ProjectSummary):
    """A project as the home page's card shows it: its identity, what it is
    about, and how it stands. Country and year come from the draft and are
    absent while the draft has none."""

    country_code: str | None = None
    target_year: int | None = None
    #: The project's ``overall_status`` (``AnalysisStateService.overall_statuses``).
    status: AnalysisStatus
    #: When its latest workflow finished, whatever the outcome.
    last_run_at: datetime | None = None
    #: The study area its current prepared data covers: geodesic area, and an
    #: SVG path in a 160 x 100 box. Absent until data preparation has run.
    area_km2: float | None = None
    outline_path: str | None = None


@router.get("/cards", status_code=status.HTTP_200_OK)
async def list_project_cards(
    request: Request,
    repo: ProjectConfigRepoDep,
    analysis: AnalysisStateDep,
    gate: DbGateDep,
) -> list[ProjectCard]:
    """The caller's projects as the home page shows them, each with its status
    and when it last ran. Most recent activity first: a project's last run, or
    its creation when it is newer, so a new project or a copy is not listed
    below every project that ran before it.

    ``GET /api/v1/projects`` stays the bare identity list that the top bar and
    the resume check read on every page."""

    identity = request_identity(request)
    plane = getattr(request.app.state, "control_plane", None)

    def _cards() -> list[ProjectCard]:
        records = _listed(repo, identity)
        # ponytail: one draft read per project; one SELECT with the drafts if
        # lists reach hundreds.
        drafts = {record.id: repo.get_draft(record.id) for record in records}
        statuses = analysis.overall_statuses(drafts)
        last_runs = analysis.last_run_times()
        thumbnails = plane.region_thumbnail.by_project("") if plane else {}
        cards = [
            ProjectCard(
                **ProjectSummary.from_record(record).model_dump(),
                country_code=_draft_country(drafts[record.id]),
                target_year=_draft_year(drafts[record.id]),
                status=statuses[record.id],
                last_run_at=last_runs.get(str(record.id)),
                **_thumbnail_fields(thumbnails.get(str(record.id))),
            )
            for record in records
        ]
        return sorted(cards, key=_latest_activity, reverse=True)

    return await gate.run(_cards, label="projects:cards")


def _listed(repo: ProjectConfigRepository, identity: Any) -> list[ProjectRecord]:
    """The caller's projects, newest first: owner-scoped in storage (§5.1), or
    every project when there is no identity (``disabled`` mode)."""
    if identity is None:
        return repo.list_projects()
    return repo.list_projects_for_owner(str(identity.user.id))


def _draft_country(draft: Mapping[str, object] | None) -> str | None:
    country = draft.get("country") if draft else None
    code = country.get("code") if isinstance(country, dict) else None
    return code if isinstance(code, str) else None


def _draft_year(draft: Mapping[str, object] | None) -> int | None:
    year = draft.get("target_year") if draft else None
    return year if isinstance(year, int) and not isinstance(year, bool) else None


def _thumbnail_fields(thumbnail: RegionThumbnail | None) -> dict[str, Any]:
    if thumbnail is None:
        return {}
    return {"area_km2": thumbnail.area_km2, "outline_path": thumbnail.outline_path}


def _latest_activity(card: ProjectCard) -> datetime:
    def aware(moment: datetime) -> datetime:
        return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)

    created = aware(card.created_at)
    return max(created, aware(card.last_run_at)) if card.last_run_at else created


@router.put("/{project_id}/draft", status_code=status.HTTP_200_OK)
async def save_draft(
    project_id: UUID,
    draft: DraftBody,
    request: Request,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
    link_keys: GtfsLinkKeysDep,
    create_if_absent: bool = False,
) -> ProjectSummary:
    """Persist the project's work-in-progress draft config.

    Unlike apply (a complete, validated ``ProjectConfig``), this accepts
    a **partial** config object and stores it verbatim. Only ``name`` /
    ``codename`` are required (for the ``projects`` identity row); every
    other section is optional. Completeness is validated only at apply.

    Update-only by default: an unknown ``project_id`` is ``404``. Pass
    ``create_if_absent=true`` to create, which is the one call the client
    makes when the user actually asks for a new project. This used to
    upsert unconditionally, so any writer could conjure a project from any
    id — a save against a deleted project brought it back under the blank
    default name, which is what a stale resume pointer and a tab left open
    across a delete both did.

    A **query parameter**, deliberately not a body field: ``DraftBody`` is
    ``extra="allow"`` and the whole body is stored verbatim as the draft
    config, so a flag in the body would be persisted as project config.

    This is the one project route the ownership guard cannot ride (§5.1): the
    create path must NOT 404 an absent project. Ownership is enforced in-body
    instead — an existing project owned by someone else is 404 (fail-closed),
    and a create stamps the authenticated owner on INSERT.

    Not quite verbatim: a pasted timetable link is stored without its query
    string, which may hold its key. The query is sealed in the project's store
    first (``GtfsLinkKeys.keep``), and the keys of links the draft no longer
    has are dropped once it is saved. Without a ring to seal it with, a new
    link with a query string is refused (``gtfs_link_key_unkept``)."""

    identity = request_identity(request)
    owner_id = None if identity is None else str(identity.user.id)

    def _save() -> ProjectSummary:
        record = _store_draft(
            repo,
            link_keys,
            ProjectId(project_id),
            draft.model_dump(),
            owner_id=owner_id,
            create_if_absent=create_if_absent,
        )
        return ProjectSummary.from_record(record)

    return await gate.run(_save, label="projects:save-draft")


class DuplicateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: The copy's id, chosen by the client: a retry after a timeout sends the
    #: same one and gets the copy already made instead of a second.
    project_id: UUID
    name: str = Field(min_length=1)


@router.post(
    "/{project_id}/duplicate",
    status_code=status.HTTP_201_CREATED,
    dependencies=[_OWN],
    responses=problem_responses(409),
)
async def duplicate_project(
    project_id: UUID,
    body: DuplicateBody,
    request: Request,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
    link_keys: GtfsLinkKeysDep,
) -> ProjectSummary:
    """A new project with this project's settings under a new name, owned by the
    caller. Settings only: no prepared data and no runs, as running it is its own
    decision. Timetable link keys go with the settings.

    A retry with the same ``project_id`` returns the copy already made; an id
    that names any other project is refused (``project_id_taken``)."""

    identity = request_identity(request)
    owner_id = None if identity is None else str(identity.user.id)

    def _duplicate() -> ProjectSummary:
        source = ProjectId(project_id)
        target = ProjectId(body.project_id)
        settings = {**(repo.get_draft(source) or {}), "name": body.name}
        existing = _owned_or_absent(repo, target, owner_id)
        if existing is None:
            record = _store_draft(
                repo,
                link_keys,
                target,
                {**settings, "codename": repo.get_project(source).codename},
                owner_id=owner_id,
                create_if_absent=True,
            )
        elif _without_codename(repo.get_draft(target)) == _without_codename(settings):
            record = existing
        else:
            raise ProjectIdTakenError()
        link_keys.copy(source, target, settings)
        return ProjectSummary.from_record(record)

    return await gate.run(_duplicate, label="projects:duplicate")


def _owned_or_absent(
    repo: ProjectConfigRepository, project_id: ProjectId, owner_id: str | None
) -> ProjectRecord | None:
    """The caller's project ``project_id``, or ``None`` when there is none.
    Someone else's is 404, never 403 (§5.1): its existence is not disclosed."""
    try:
        existing = repo.get_project(project_id)
    except UnknownProjectError:
        return None
    if owner_id is not None and existing.owner_id != owner_id:
        raise UnknownProjectError(str(project_id))
    return existing


def _store_draft(
    repo: ProjectConfigRepository,
    link_keys: GtfsLinkKeys,
    project_id: ProjectId,
    draft: dict[str, Any],
    *,
    owner_id: str | None,
    create_if_absent: bool,
) -> ProjectRecord:
    """Save ``draft`` as the caller's project ``project_id``: each pasted link's
    key sealed apart first, and the keys of links it no longer has dropped."""
    _owned_or_absent(repo, project_id, owner_id)
    try:
        config = link_keys.keep(
            project_id, draft, stored=lambda: repo.get_draft(project_id)
        )
    except LinkKeysNotKept as exc:
        raise GtfsLinkKeyUnkept() from exc
    record = repo.save_draft(
        project_id,
        name=draft["name"],
        codename=draft["codename"],
        config=config,
        create_if_absent=create_if_absent,
        owner_id=owner_id,
    )
    link_keys.forget_removed(project_id, config)
    return record


def _without_codename(draft: Mapping[str, object] | None) -> dict[str, object]:
    """A draft compared as settings: the store assigns a copy its own codename."""
    return {key: value for key, value in (draft or {}).items() if key != "codename"}


@router.get("/{project_id}/draft", status_code=status.HTTP_200_OK, dependencies=[_OWN])
async def get_draft(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
) -> dict[str, Any]:
    """The project's current draft config. 404s distinguish an unknown
    project (``not_found``) from a project that has no draft yet
    (``no_draft``); the web store hydrates from defaults on either.

    YAML rendering is served by the stateless ``POST /api/v1/config/annotate``
    (which renders the *current* client config, not the persisted draft)."""

    def _get() -> dict[str, Any]:
        repo.get_project(ProjectId(project_id))  # → 404 not_found if absent
        draft = repo.get_draft(ProjectId(project_id))
        if draft is None:
            raise DraftNotFoundError(str(project_id))
        return draft

    return await gate.run(_get, label="projects:get-draft")


@router.delete(
    "/{project_id}", status_code=status.HTTP_202_ACCEPTED, dependencies=[_OWN]
)
async def delete_project(
    project_id: UUID, request: Request, repo: ProjectConfigRepoDep, gate: DbGateDep
) -> ProjectDeletionOut:
    """Delete a project and ALL its state — global rows (snapshots/runs/tasks),
    the per-project spatial DB, and on-disk artifacts. **Irreversible, and once
    started, uncancellable.**

    ``202`` with an operation to follow, ``404`` if the project is unknown,
    ``409`` if a workflow is running or another process owns the project's
    database. Both refusals are answered *before* a ledger row exists, so the
    interactive caller still gets its interactive answer.

    202 rather than 204 for the same reason account deletion is: the work spans
    DuckDB, the filesystem and the control plane, it is recorded in a durable
    ledger, and it survives a restart. A 204 claimed the whole thing had
    finished when the caller's connection happened to outlive it — and gave a
    deletion that *did* stop half-way no surface at all to see or resume from.
    ``GET /api/v1/project-deletions/{operation_id}`` is that surface.

    ``403`` for the SERVER-SEEDED built-in example — the unowned row the startup
    reconcile maintains. The guard keys on ownership, not on the codename alone:
    a project instantiated from a template, and a user's own copy of an example,
    are ordinary owned projects and must be as deletable as any other. Only the
    row the server seeds and then has to defend from its own users is refused,
    and a fresh startup would re-seed it regardless.

    The guard lives HERE, not in ``backend.delete_project`` — the reconcile's own
    reset path calls the backend directly and MUST still be able to remove it.
    """

    identity = request_identity(request)
    requested_by = None if identity is None else str(identity.user.id)

    def _start() -> ProjectDeletionOut:
        # Before anything is mutated, and before an operation is opened: a
        # project that is busy or unknown should get its answer without a ledger
        # row being created for work that is not going to start.
        assert_not_busy(request, project_id)
        record = repo.get_project(ProjectId(project_id))  # -> 404 if unknown
        if is_builtin_fixture(record):
            raise ProtectedProjectError(record.codename)
        # The service owns the stage order, including the two parts that are
        # easy to get wrong: the lock sidecars survive the storage wipe because
        # the claim is still held, and the control-plane mirror rows go LAST so
        # a project with files still on disk keeps reading as busy. Deleting
        # the mirror is not left to the FK cascade — that keys off the mirror
        # row itself, and deletion removes the authoritative DuckDB row, so the
        # cascade never fires on this path.
        service = service_for_app(request.app)
        if service is None:
            # No control plane, so nowhere durable to record stages and no
            # mirror rows to clean — an app built by `create_app` without a
            # workflow plane. The primitives are the same ones the service
            # drives; what is missing is only the ledger over them, so this
            # path finishes inline and reports itself as already done.
            backend = request.app.state.backend
            pid = ProjectId(project_id)
            with backend.exclusive_project_files(pid):
                backend.delete_project_records_if_present(pid)
                backend.remove_project_storage_if_present(pid)
            backend.remove_project_directory_if_present(pid)
            return ProjectDeletionOut(
                operation_id="", project_id=str(project_id), status="done"
            )
        return project_deletion_out(
            service.request_and_start(str(project_id), requested_by=requested_by)
        )

    return await gate.run(_start, label="projects:delete")


@router.post(
    "/{project_id}/reset",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_OWN],
)
async def reset_project(project_id: UUID, request: Request) -> Response:
    """Reset a project's DATA but KEEP its config — wipes features/observations/
    indicator results + derived artifacts and the project's runs/tasks, leaving
    the project identity, draft, and config snapshots so a re-apply rebuilds it
    from scratch. The data-only counterpart to ``DELETE /{id}``.

    ``204`` on success, ``404`` if the project is unknown, ``409`` if a workflow
    is running or another process owns the project's database. The backend
    orchestrates the cross-tier + filesystem wipe."""
    plane = getattr(request.app.state, "control_plane", None)

    def _reset() -> None:
        assert_not_busy(request, project_id)
        reset_project_data(request.app.state.backend, plane, ProjectId(project_id))

    await request.app.state.db_gate.run(_reset, label="projects:reset")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{project_id}/curated-integrity",
    status_code=status.HTTP_200_OK,
    response_model=CuratedIntegrityAudit,
    dependencies=[_OWN],
)
async def audit_project_curated_integrity(
    project_id: UUID, request: Request, gate: DbGateDep
) -> CuratedIntegrityAudit:
    """Audit current curated dependent rows for one project.

    This is the production diagnostic for stale canonical attachments: current
    observations on retired features, current relationships with retired
    endpoints, and choropleth layers whose current features lack current values.
    """
    backend = request.app.state.backend
    pid = ProjectId(project_id)

    def _audit() -> CuratedIntegrityAudit:
        backend.project_config.get_project(pid)
        assert_not_busy(request, project_id)
        project_backend = backend.open_project_backend(pid)
        return audit_curated_integrity(project_backend)

    return await gate.run(_audit, label="curated-integrity:audit")


@router.post(
    "/{project_id}/curated-integrity/repair",
    status_code=status.HTTP_200_OK,
    response_model=CuratedIntegrityAudit,
    dependencies=[_OWN],
)
async def repair_project_curated_integrity(
    project_id: UUID, request: Request, gate: DbGateDep
) -> CuratedIntegrityAudit:
    """Retire invalid current dependent rows and invalidate layer cache.

    The repair is intentionally conservative: it does not guess-remap values.
    Affected projects should be re-applied afterwards so loaders re-emit
    authoritative observations against current feature row IDs.
    """
    backend = request.app.state.backend
    pid = ProjectId(project_id)

    def _repair() -> CuratedIntegrityAudit:
        backend.project_config.get_project(pid)
        assert_not_busy(request, project_id)
        project_backend = backend.open_project_backend(pid)
        audit = repair_curated_integrity(project_backend)
        backend.project_layers_manifest.delete(pid)
        return audit

    return await gate.run(_repair, label="curated-integrity:repair")


class SnapshotSummary(BaseModel):
    """Trimmed snapshot row for list endpoints — omits ``config_json``."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    project_id: UUID
    config_version: int
    config_hash: str
    source: Literal["web_form", "yaml_import", "api", "cli"]
    code_version: str
    created_by: str | None
    created_at: datetime

    @classmethod
    def from_snapshot(cls, snapshot: ConfigSnapshot) -> SnapshotSummary:
        created_at = snapshot.created_at
        return cls(
            id=snapshot.id,
            project_id=snapshot.project_id,
            config_version=snapshot.config_version,
            config_hash=snapshot.config_hash,
            source=snapshot.source,
            code_version=snapshot.code_version,
            created_by=snapshot.created_by,
            # DuckDB hands back a naive timestamp, which serializes without an
            # offset and is no RFC 3339 date-time; it is UTC.
            created_at=(
                created_at
                if created_at.tzinfo is not None
                else created_at.replace(tzinfo=UTC)
            ),
        )


@router.get(
    "/{project_id}/snapshots", status_code=status.HTTP_200_OK, dependencies=[_OWN]
)
async def list_snapshots(
    project_id: UUID,
    request: Request,
    response: Response,
    repo: ProjectConfigRepoDep,
    gate: DbGateDep,
    limit: PageSize = DEFAULT_PAGE_SIZE,
    page_token: PageToken = None,
) -> PageEnvelope[SnapshotSummary]:
    snapshots = await gate.run(
        lambda: repo.list_snapshots(ProjectId(project_id)), label="projects:snapshots"
    )  # newest-first

    start = 0
    if page_token is not None:
        # Decode errors propagate as typed exceptions; the central
        # exception handlers in ``ghsci.api.errors`` translate them to
        # RFC 9457 problem+json.
        cursor = decode_cursor(page_token)
        after_id = cursor.get("after_id")
        for index, snapshot in enumerate(snapshots):
            if str(snapshot.id) == after_id:
                start = index + 1
                break
        else:
            # Cursor refers to a snapshot we no longer have — treat as
            # exhausted rather than an error so retries on a re-imported
            # project don't loop.
            return PageEnvelope[SnapshotSummary](items=[])

    page = snapshots[start : start + limit]
    next_token: str | None = None
    if len(snapshots) > start + limit:
        next_token = encode_cursor({"after_id": str(page[-1].id)})

    link_next(request, response, next_token)
    return PageEnvelope[SnapshotSummary](
        items=[SnapshotSummary.from_snapshot(s) for s in page],
        next_page_token=next_token,
        total_estimate=len(snapshots),
    )


@router.get(
    "/{project_id}/snapshots/{snapshot_id}",
    status_code=status.HTTP_200_OK,
    dependencies=[_OWN],
    # The snapshot as JSON, or its config as a YAML download per `Accept`.
    response_class=Response,
    responses={200: content("application/json", "application/yaml")},
)
async def get_snapshot(
    project_id: UUID,
    snapshot_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
    gate: DbGateDep,
) -> Response:
    snapshot = await gate.run(
        lambda: repo.get_snapshot(ConfigSnapshotId(snapshot_id)),
        label="snapshots:get",
    )
    if snapshot.project_id != project_id:
        # Snapshot exists but belongs to a different project; surface as
        # 404 to avoid leaking cross-project ids via timing.
        raise UnknownSnapshotError(str(snapshot_id))

    if "yaml" in request.headers.get("accept", ""):
        return Response(
            content=project_config_json_to_yaml(snapshot.config_json),
            media_type="application/yaml",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="snapshot-{snapshot.id}.yaml"'
                ),
            },
        )
    return Response(
        content=snapshot.model_dump_json(),
        media_type="application/json",
    )
