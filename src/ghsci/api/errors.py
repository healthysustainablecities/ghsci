"""RFC 9457 Problem Details translation for typed errors.

One central mapping per ``17_API_DESIGN.md``. New typed error classes
land here as their domains come online (M2+ for storage ports, M6 for
orchestration).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, ClassVar, Final

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from ghsci.api.body import JsonParseError
from ghsci.api.pagination import (
    InvalidCursorError,
    UnsupportedCursorVersionError,
)
from ghsci.api.vocabulary import request_locale, translate
from ghsci.i18n import BASE_LOCALE
from ghsci.settings.serialization import YamlParseError
from ghsci.storage.errors import (
    NotFoundError,
    StorageError,
    UnresolvableConfigError,
)
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    UnknownProjectError,
    UnknownSnapshotError,
)

_log = logging.getLogger("ghsci.api")

#: A problem's ``type`` is this base plus its ``code``: a promise that
#: ``docs/errors.md`` has a row for it.
PROBLEM_TYPE_BASE: Final = "https://docs.ghsci.org/errors/"


def problem_type(code: str) -> str:
    """The ``type`` URI of the problem ``code``."""
    return f"{PROBLEM_TYPE_BASE}{code}"


class ProblemError(Exception):
    """Base for app-defined errors that map to a *static* RFC 9457 problem.

    A single handler (:func:`problem_error_handler`, registered against this base)
    serves every subclass via MRO dispatch — the subclass declares its HTTP
    mapping as class attributes plus optional per-instance ``context`` / ``detail``,
    so adding an app error no longer means adding a near-identical handler +
    registration. External exceptions (pydantic / FastAPI / storage / pagination)
    keep their own handlers — we can't add these attributes to classes we don't own.
    """

    http_status: ClassVar[int]
    problem_code: ClassVar[str]
    problem_title: ClassVar[str]
    problem_detail: ClassVar[str | None] = None
    """Static detail; ``None`` falls back to ``str(self)`` (the exception message).
    ``{name}`` placeholders are filled from :meth:`problem_context`, so a
    translation (``ghsci.api.vocabulary``) can place the same values."""
    problem_detail_variant: ClassVar[str | None] = None
    """Names this detail when several share one ``problem_code``, so each has
    its own translation key (:meth:`detail_key`)."""
    retry_after_s: int | None = None
    """Seconds to advertise in ``Retry-After`` (a transient 503 or a 429);
    ``None`` sends no such header. Declarative so a transient error states its
    back-off on the class instead of overriding :meth:`problem_headers`."""

    @classmethod
    def detail_key(cls) -> str:
        """The catalogue key of :attr:`problem_detail`."""
        part = cls.problem_detail_variant or "detail"
        return f"error.{cls.problem_code}.{part}"

    def problem_context(self) -> dict[str, Any] | None:
        """Per-instance ``context`` object for the problem body (default: none)."""
        return None

    def problem_headers(self) -> dict[str, str] | None:
        """Per-instance response headers. Default: ``Retry-After`` when
        :attr:`retry_after_s` is set, otherwise none. Override for anything
        else (``WWW-Authenticate``) — the handler forwards whatever this
        returns."""
        if self.retry_after_s is None:
            return None
        return {"Retry-After": str(self.retry_after_s)}


class RegionResolutionError(ProblemError):
    """A region preview/resolve request could not be turned into a valid ROI."""

    http_status = 400
    problem_code = "region_resolution_failed"
    problem_title = "Region could not be resolved"


class GeocoderUnavailableError(ProblemError):
    """The geocoding provider could not be reached.

    Separate from :class:`RegionResolutionError` on purpose. That one is a 400
    meaning "this region cannot be resolved", which the client's retry policy
    correctly skips; a provider outage is transient, is nobody's input error,
    and a place picker must be able to say "try again" rather than printing the
    upstream URL. 503 + ``Retry-After`` is what makes the shared retry helper do
    the right thing without the UI special-casing a message.
    """

    http_status = 503
    problem_code = "geocoder_unavailable"
    problem_title = "Place search is temporarily unavailable"
    retry_after_s = 2


class TileUnavailableError(ProblemError):
    """A dynamic map tile ran past its read timeout.

    503 + ``Retry-After``, like a geocoder outage: transient, nobody's input
    error, and the map asks for the tile again on its next pan. Never cached,
    so the retry recomputes it."""

    http_status = 503
    problem_code = "tile_read_timeout"
    problem_title = "This part of the map is taking too long"
    retry_after_s = 2


class IndicatorTileRequestError(ProblemError):
    """An ``?indicator=`` tile request names something a grid tile cannot carry:
    a result set of another grain, one still computing, a non-grid layer, or a
    scenario overlay. The request, not the server, is what has to change."""

    http_status = 422
    problem_code = "indicator_tile_invalid"
    problem_title = "This indicator cannot be drawn on these tiles"


class GridPyramidUnavailableError(ProblemError):
    """The current grid has no stored block pyramid yet, so its tiles cannot
    carry indicator values. Transient: the project's next run builds it. The
    map shows the indicator's summary meanwhile."""

    http_status = 409
    problem_code = "grid_pyramid_unavailable"
    problem_title = "This map is not ready to show indicator values yet"


class ActiveWorkflowConflictError(ProblemError):
    """A workflow is already in flight for this project and scenario.

    Structural rather than advisory: a partial unique index rejects the second
    insert, so this cannot be lost to a read-before-write race. The client's
    remedy is to follow the running one, not to retry.
    """

    http_status = 409
    problem_code = "active_workflow_exists"
    problem_title = "A workflow is already running for this project"

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        super().__init__(f"project {project_id} already has a workflow in flight")

    def problem_context(self) -> dict[str, Any] | None:
        return {"project_id": self.project_id}


class WorkflowRequestInvalidError(ProblemError):
    """A workflow command names an unknown or inconsistent phase selection."""

    http_status = 422
    problem_code = "workflow_request_invalid"
    problem_title = "The workflow request is not valid"


class WorkflowUnavailableError(ProblemError):
    """The API was assembled without its durable workflow control plane."""

    http_status = 503
    problem_code = "workflow_unavailable"
    problem_title = "Workflow execution is not available"
    problem_detail = (
        "This server instance has no durable workflow control plane configured."
    )


class InvalidIdempotencyKeyError(ProblemError):
    """The ``Idempotency-Key`` header is present but unusable.

    Rejected rather than accepted verbatim, because the failures a weak key
    produces are silent ones. An empty header — what a client sends when it
    templates the value and the variable is blank — is a *key*, not the absence
    of one, so the client's next request replays the first workflow instead of
    starting the run it asked for. Two callers on one project both using
    ``retry`` collide the same way, one of them receiving a workflow it did not
    create. Which grammar applies per surface is ``api/idempotency.py``'s
    single decision; the message carries the specifics.
    """

    http_status = 400
    problem_code = "invalid_idempotency_key"
    problem_title = "Idempotency-Key is not usable"


class IdempotencyKeyConflictError(ProblemError):
    """One key, two different requests — on ANY idempotent surface (workflow
    runs, template instantiation, ownership transfers).

    Returning the first operation's result for the second would hide a client
    bug behind a success, so the mismatch is reported rather than absorbed.
    The single conflict class/code for the whole API: clients branch on one
    ``idempotency_key_conflict``, not per-surface dialects.

    422, as draft-ietf-httpapi-idempotency-key-header-08 §2.7 asks for a key
    reused with a different payload: the request is well-formed and no retry
    of it can succeed. It was a 409, the status the draft keeps for a retry
    that arrives while the first request is still being processed.
    """

    http_status = 422
    problem_code = "idempotency_key_conflict"
    problem_title = "Idempotency key was used for a different request"


class PhasePrerequisiteStaleError(ProblemError):
    """A workflow phase was requested whose upstream phase is not current.

    The server never silently broadens a request (ADR 0003 §13): running the
    blocking phase too might be what the user wants, but deciding that for them
    turns "recompute indicators" into a fifteen-minute data-preparation run
    they did not ask for. So the refusal names the blocking phase and the phase
    a broader request would have to start from, and the client offers it.
    """

    http_status = 409
    problem_code = "phase_prerequisite_stale"
    problem_title = "Phase prerequisite is not current"

    def __init__(
        self, *, requested_phase: str, blocking_phase: str, recommended_start_phase: str
    ) -> None:
        self.requested_phase = requested_phase
        self.blocking_phase = blocking_phase
        self.recommended_start_phase = recommended_start_phase
        super().__init__(
            f"phase {requested_phase!r} cannot run because {blocking_phase!r} is "
            "not current"
        )

    def problem_context(self) -> dict[str, Any] | None:
        return {
            "requested_phase": self.requested_phase,
            "blocking_phase": self.blocking_phase,
            "recommended_start_phase": self.recommended_start_phase,
        }


class PipelineRunningError(ProblemError):
    """A project-DB read was attempted while an apply holds the project DB
    lock (the worker owns it read-write exclusively). Maps to RFC 9457 409
    ``pipeline_running`` — the client polls until the apply completes."""

    http_status = 409
    problem_code = "pipeline_running"
    problem_title = "Pipeline running"

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        super().__init__(
            f"an apply is in progress for project {project_id}; "
            "project data is unavailable until it completes"
        )

    def problem_context(self) -> dict[str, Any] | None:
        return {"project_id": self.project_id}


class SupersededGenerationError(ProblemError):
    """A dynamic tile was requested under a map generation this project really
    did build, but no longer serves. The generated bytes come from the CURRENT
    canonical tables, so answering 200 would return one generation's data under
    another's immutable URL. Maps to RFC 9457 410 — gone, and not coming back;
    the client re-reads the layers manifest for the live generation. A version
    naming no run of this project is fiction, and 404s instead."""

    http_status = 410
    problem_code = "superseded_generation"
    problem_title = "Map generation superseded"

    def __init__(self, *, project_id: str, requested: str, current: str | None) -> None:
        self.project_id = project_id
        self.requested = requested
        self.current = current
        super().__init__(
            f"map generation {requested} is superseded for project {project_id}; "
            f"current generation is {current or '<none built>'}"
        )

    def problem_context(self) -> dict[str, Any] | None:
        return {
            "project_id": self.project_id,
            "requested_generation": self.requested,
            "current_generation": self.current,
        }


class ProjectIdTakenError(ProblemError):
    """A copy was asked for under the id of a project that is not that copy.

    The client chooses a copy's id so that a retry lands on the copy already
    made rather than making a second. An id that names a different project
    would overwrite it, so it is refused. Maps to RFC 9457 409."""

    http_status = 409
    problem_code = "project_id_taken"
    problem_title = "That project id is already in use"
    problem_detail = "Another project already has this id. Retry with a new one."


class DraftNotFoundError(ProblemError):
    """``GET …/draft`` for a project that has no draft yet. Distinct from
    ``UnknownProjectError`` so the 404 body says "no draft" rather than the
    misleading "project not found" (the web store hydrates from defaults on
    this 404 either way)."""

    http_status = 404
    problem_code = "no_draft"
    problem_title = "Draft not found"

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        super().__init__(f"project {project_id} has no draft config")

    def problem_context(self) -> dict[str, Any] | None:
        return {"project_id": self.project_id}


class ProtectedProjectError(ProblemError):
    """``DELETE /projects/{id}`` targeted the SERVER-SEEDED copy of a built-in
    example — an unowned row the startup reconcile maintains. A user's own copy
    of the same example is an ordinary owned project and stays deletable; only
    the fixture the server defends from its own users is refused (a fresh
    startup would re-seed it anyway). Maps to RFC 9457 403."""

    http_status = 403
    problem_code = "protected_project"
    problem_title = "Built-in example cannot be deleted"

    def __init__(self, codename: str) -> None:
        self.codename = codename
        super().__init__(
            f"project {codename!r} is the server-seeded built-in example "
            "fixture and cannot be deleted"
        )

    def problem_context(self) -> dict[str, Any] | None:
        return {"codename": self.codename}


class ApiRouteNotFoundError(ProblemError):
    """No API route matched the request path.

    Raised by the ``/api`` catch-all guard, which exists because the SPA is
    mounted at ``/``: FastAPI's frontend fallback serves ``index.html`` for any
    request whose ``Accept`` admits HTML *or a bare* ``*/*`` — the default for
    ``curl`` and ``requests`` — so a mistyped API path would otherwise answer
    HTML 200 instead of a problem document.

    Deliberately an API-owned error rather than ``storage.NotFoundError``: a
    transport-routing failure is not a storage lookup, and reusing the storage
    vocabulary for it would blur that boundary. The wire shape is identical.
    """

    http_status = 404
    problem_code = "not_found"
    problem_title = "Resource not found"


class InstantiationRequiresIdentityError(ProblemError):
    """Instantiation was attempted with no authenticated identity.

    Only reachable in ``disabled`` mode, where there is no identity to own the
    result. An unowned project is invisible to every user once authentication
    is enabled — the seeded Las Palmas row proved that the hard way — so this
    refuses rather than creating one. Maps to RFC 9457 409.
    """

    http_status = 409
    problem_code = "instantiation_requires_identity"
    problem_title = "Templates need an account to instantiate into"
    problem_detail = (
        "A project created from a template belongs to the user who created it, "
        "so instantiation is unavailable while authentication is disabled."
    )


class TemplateChangedError(ProblemError):
    """The client approved one version of a template and instantiated against
    another. The estimates, settings and preview they were shown all belong to
    the version they approved, so substituting silently would run something
    they never agreed to. Maps to RFC 9457 409."""

    http_status = 409
    problem_code = "template_changed"
    problem_title = "Template changed since it was shown"

    def __init__(self, template_id: str, live_version: str) -> None:
        self.template_id = template_id
        self.live_version = live_version
        super().__init__(
            f"template {template_id!r} is now version {live_version}; "
            "review it again before instantiating"
        )

    def problem_context(self) -> dict[str, Any] | None:
        return {"template_id": self.template_id, "live_version": self.live_version}


class TemplateAlreadyInstantiatedError(ProblemError):
    """This owner already has a project from this template.

    A second copy is indistinguishable from the first — same name, same config,
    created the same day — so a project list holding both cannot tell the user
    which is which, and each one costs a full analysis run to fill. One per
    owner is the rule; a user who genuinely wants a fresh start deletes theirs.

    409 rather than 200-with-the-existing-project: the caller asked to CREATE
    something and nothing was created, and a client that silently treated the
    old project as new would report success for work that never happened. The
    existing project's id rides along in the problem context so the UI can offer
    to open it instead of leaving the user at a dead end.
    """

    http_status = 409
    problem_code = "template_already_instantiated"
    problem_title = "You already have a project from this template"

    def __init__(self, template_id: str, project_id: str, project_name: str) -> None:
        self.template_id = template_id
        self.project_id = project_id
        self.project_name = project_name
        super().__init__(
            f"template {template_id!r} is already instantiated as "
            f"{project_name!r}; open it, or delete it to start again"
        )

    def problem_context(self) -> dict[str, Any] | None:
        return {
            "template_id": self.template_id,
            "project_id": self.project_id,
            "project_name": self.project_name,
        }


class TemplateDeletionInFlightError(ProblemError):
    """The previous project from this template is still being deleted.

    Deletion answers 202 and runs in stages, removing the control-plane mirror
    row LAST so a project with files still on disk keeps reading as busy. For
    the seconds that takes, the authoritative tier has already dropped the row
    while the mirror still holds ``(owner_id, codename)``.

    Instantiating in that window used to half-succeed: DuckDB saw the codename
    free and committed, the mirror insert hit its unique index, and the caller
    got a mirror-inconsistency error naming a project that really had been
    created. Refusing up front leaves nothing behind, and the condition clears
    on its own — hence "in a moment" rather than an action to take.
    """

    http_status = 409
    problem_code = "template_deletion_in_flight"
    problem_title = "The previous project from this template is still being deleted"

    def __init__(self, template_id: str) -> None:
        self.template_id = template_id
        super().__init__(
            "the previous project from this template is still being deleted; "
            "try again in a moment"
        )

    def problem_context(self) -> dict[str, Any] | None:
        return {"template_id": self.template_id}


class MirrorReconciliationError(ProblemError):
    """The authoritative project was created but the control-plane mirror could
    not be brought into line.

    Deliberately retryable rather than a failure: the project EXISTS, and
    replaying the same idempotency key finds it and repairs the mirror. Telling
    the caller it failed would invite them to create a second one.
    """

    http_status = 503
    problem_code = "mirror_reconciliation_failed"
    problem_title = "Project created, mirror not yet consistent"
    retry_after_s = 2

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        super().__init__(
            f"project {project_id} was created but its control-plane mirror is "
            "not yet consistent; retry the same request"
        )

    def problem_context(self) -> dict[str, Any] | None:
        return {"project_id": self.project_id}


class UploadRejectedError(ProblemError):
    """A file upload was rejected before/at storage — uploads disabled (no
    ``uploads_dir``), unknown profile ``kind``, or a disallowed file type.
    Maps to RFC 9457 400."""

    http_status = 400
    problem_code = "upload_rejected"
    problem_title = "Upload rejected"


class GtfsNoStudyArea(ProblemError):
    """Timetables are found for the study area, and the project has none yet."""

    http_status = 409
    problem_code = "gtfs_no_study_area"
    problem_title = "Set the study area first"
    problem_detail = "Timetables are found for the study area. Set it under Region."


class GtfsCatalogueUnavailable(ProblemError):
    """The Mobility Database catalogue could not be read, and no copy is cached."""

    http_status = 503
    problem_code = "gtfs_catalogue_unavailable"
    problem_title = "The timetable catalogue cannot be reached"
    problem_detail = "Try again in a few minutes."
    retry_after_s = 60


class GtfsFeedUnreadable(ProblemError):
    """A feed's zip could not be fetched or read for its check."""

    http_status = 422
    problem_code = "gtfs_feed_unreadable"
    problem_title = "This timetable could not be read"
    problem_detail = "Its file could not be downloaded, or it is not a GTFS zip."


class GtfsCheckedOnAdd(ProblemError):
    """The feed's server cannot send parts of the zip, so the quick check cannot
    read it; the full check reads it once it is added."""

    http_status = 422
    problem_code = "gtfs_checked_on_add"
    problem_title = "This timetable is checked when you add it"
    problem_detail = (
        "Its server sends the file whole, so it is checked once downloaded."
    )


class GtfsDaysInvalid(ProblemError):
    """The project's GTFS hours or days cannot be measured: a band that is not
    ``HH:MM:SS`` or ends before it starts, or a stated day the hours do not cover."""

    http_status = 422
    problem_code = "gtfs_service_day_invalid"
    problem_title = "These days or hours cannot be used"
    problem_detail = (
        "Hours are HH:MM:SS with the end after the start (past midnight as "
        "25:00:00), and a day set must be one the hours measure."
    )


class GtfsLinkRefused(ProblemError):
    """A pasted link is not one ghsci fetches."""

    http_status = 422
    problem_code = "gtfs_link_refused"
    problem_title = "This link cannot be used"
    problem_detail = (
        "Give an https link to a GTFS .zip on the public internet, with no name or "
        "password in it."
    )


class GtfsLinkKeyUnkept(ProblemError):
    """A pasted link with a query string (its key), and no ring on this server
    to keep it sealed apart from the project (``gtfs.link_secret_keys``)."""

    http_status = 422
    problem_code = "gtfs_link_key_unkept"
    problem_title = "This server cannot keep the key in this link"
    problem_detail = (
        "The part after the ? may hold a key, and this server has no way to keep "
        "one safe. Use a link without one, or ask the administrator to set "
        "GHSCI_GTFS__LINK_SECRET_KEYS."
    )


class GtfsBusy(ProblemError):
    """Every check slot is taken; the caller retries shortly."""

    http_status = 503
    problem_code = "gtfs_busy"
    problem_title = "Many timetables are being checked"
    problem_detail = "Try again in a moment."
    retry_after_s = 2


class UploadContentRejectedError(UploadRejectedError):
    """The file's first bytes are not a format its upload kind accepts, whatever
    its extension says (the browser checks extensions and sizes; only the server
    reads the content)."""

    problem_detail: ClassVar[str] = (
        "the file's content is not an accepted {kind} format (its extension says {ext})."
    )
    problem_detail_variant = "content"

    def __init__(self, kind: str, ext: str) -> None:
        self.kind = kind
        self.ext = ext
        super().__init__(self.problem_detail.format(kind=kind, ext=ext))

    def problem_context(self) -> dict[str, Any] | None:
        return {"kind": self.kind, "ext": self.ext}


class UploadQuotaExceededError(ProblemError):
    """An upload would take its account's uploads past
    ``storage.uploads_quota_bytes``. Maps to RFC 9457 413."""

    http_status = 413
    problem_code = "upload_quota_exceeded"
    problem_title = "Upload quota reached"
    problem_detail: ClassVar[str] = (
        "your uploads hold {used_bytes} of the {quota_bytes} bytes allowed; "
        "an administrator can raise the quota"
    )

    def __init__(self, *, used_bytes: int, quota_bytes: int) -> None:
        self.used_bytes = used_bytes
        self.quota_bytes = quota_bytes
        super().__init__(
            self.problem_detail.format(used_bytes=used_bytes, quota_bytes=quota_bytes)
        )

    def problem_context(self) -> dict[str, Any] | None:
        return {"quota_bytes": self.quota_bytes, "used_bytes": self.used_bytes}


class UploadStorageFullError(ProblemError):
    """An upload would leave the uploads volume less free space than
    ``storage.uploads_reserve_bytes``. Maps to 507 Insufficient Storage
    (RFC 4918): the request is fine, the server has no room for it."""

    http_status = 507
    problem_code = "upload_storage_full"
    problem_title = "Not enough space for this upload"
    problem_detail: ClassVar[str] = (
        "the server is short of disk space; an administrator has to free some"
    )

    def __init__(self) -> None:
        super().__init__(self.problem_detail)


class PayloadTooLargeError(ProblemError):
    """An upload exceeded its profile's ``max_size_bytes`` (enforced mid-stream,
    not from a spoofable ``Content-Length``). Maps to RFC 9457 413."""

    http_status = 413
    problem_code = "payload_too_large"
    problem_title = "Payload Too Large"
    problem_detail: ClassVar[str] = (
        "upload exceeds the {max_bytes}-byte limit for this file type"
    )

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        super().__init__(self.problem_detail.format(max_bytes=max_bytes))

    def problem_context(self) -> dict[str, Any] | None:
        return {"max_bytes": self.max_bytes}


class MaintenanceSafetyError(ProblemError):
    """A configured reset target failed path-safety validation (unsafe anchor, a
    root that is a symlink, or two category keys resolving to the same path). Raised
    **before** any state is modified. Carries only safe category keys — never an
    absolute filesystem path — so the response can't leak server paths."""

    http_status = 409
    problem_code = "maintenance_unsafe_configuration"
    problem_title = "Maintenance target configuration is unsafe"
    problem_detail = (
        "A configured reset target failed path-safety validation; no state was "
        "modified. See server logs for details."
    )

    def __init__(self, categories: list[str] | None = None) -> None:
        self.categories = categories or []
        super().__init__("maintenance target configuration is unsafe")

    def problem_context(self) -> dict[str, Any] | None:
        return {"categories": self.categories} if self.categories else None


class MaintenanceCleanupError(ProblemError):
    """One or more reset targets could not be fully cleared. The reset may be
    partially complete and is safe to retry. Carries only safe category keys."""

    http_status = 500
    problem_code = "maintenance_cleanup_failed"
    problem_title = "Maintenance cleanup failed"
    problem_detail = (
        "One or more targets could not be fully cleared; the reset may be partially "
        "complete and is safe to retry. See server logs for details."
    )

    def __init__(self, categories: list[str] | None = None) -> None:
        self.categories = categories or []
        super().__init__("maintenance cleanup failed")

    def problem_context(self) -> dict[str, Any] | None:
        return {"categories": self.categories} if self.categories else None


class MaintenanceInProgressError(ProblemError):
    """A mutating request was refused while the API is held for maintenance.

    Two very different things raise this, and saying so matters: a factory
    reset is deleting the data, whereas a deploy is draining in-flight work
    before swapping the release. Reporting a deploy as "a factory reset is in
    progress" sent an operator hunting a reset nobody had run, during an
    incident. Read-only requests are unaffected either way.
    """

    http_status = 503
    problem_code = "maintenance_in_progress"
    problem_title = "Maintenance in progress"
    #: ``None`` so the handler falls back to ``str(exc)`` — the sentence varies
    #: with the cause, and a class-level detail would silently win over it.
    problem_detail = None
    retry_after_s = 5

    _GENERIC = (
        "Maintenance is in progress; mutating requests are refused. Retry shortly."
    )
    _DETAIL = {
        "reset": (
            "A factory reset is in progress; mutating requests are refused. "
            "Retry shortly."
        ),
        "deploy": (
            "A deployment is finishing in-flight work before switching release; "
            "mutating requests are refused. Retry shortly."
        ),
    }

    def __init__(self, *, reason: str | None = None) -> None:
        self.reason = reason
        super().__init__(self._DETAIL.get(reason or "", self._GENERIC))

    def problem_context(self) -> dict[str, Any] | None:
        return {"reason": self.reason} if self.reason else None


def _problem(
    request: Request,
    *,
    status: int,
    code: str,
    title: str,
    detail: str,
    context: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": problem_type(code),
        "title": title,
        "status": status,
        "detail": detail,
        "code": code,
    }
    request_id = getattr(request.state, "request_id", None)
    trace_id = getattr(request.state, "trace_id", None)
    if request_id:
        body["request_id"] = request_id
    if trace_id:
        body["trace_id"] = trace_id
    if context:
        body["context"] = context
    headers: dict[str, str] = {}
    if request_id:
        headers["X-Request-ID"] = request_id
    traceparent = getattr(request.state, "traceparent", None)
    if traceparent:
        headers["traceparent"] = traceparent
    if extra_headers:
        headers.update(extra_headers)
    return JSONResponse(
        body,
        status_code=status,
        media_type="application/problem+json",
        headers=headers,
    )


async def problem_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """One handler for every :class:`ProblemError` subclass — registered against
    the base, so Starlette dispatches each subclass here by MRO. The exception
    carries its own HTTP mapping (status / code / title / optional context).

    ``title`` and a static ``detail`` are served in the request's language where
    a catalogue translates them (``ghsci.api.vocabulary``); ``code`` and
    ``context`` stay the contract, and logs stay English."""
    assert isinstance(exc, ProblemError)
    code = exc.problem_code
    context = exc.problem_context()

    def say(language: str) -> tuple[str, str]:
        title = translate(language, f"error.{code}.title", exc.problem_title)
        if exc.problem_detail is None:
            return title, str(exc)
        return title, translate(language, exc.detail_key(), exc.problem_detail, context)

    locale = request_locale(request, request.query_params.get("lang"))
    title, detail = say(locale)
    headers = exc.problem_headers() or {}
    if (title, detail) != say(BASE_LOCALE):
        headers = {**headers, "Content-Language": locale}
    return _problem(
        request,
        status=exc.http_status,
        code=code,
        title=title,
        detail=detail,
        context=context,
        extra_headers=headers or None,
    )


@dataclass(frozen=True)
class _StaticProblem:
    """One fixed exception→problem mapping (see ``_STATIC_PROBLEMS``)."""

    status: int
    code: str
    title: str
    #: Fixed detail sentence; ``None`` → ``str(exc)``.
    detail: str | None = None
    #: Emit ``context={context_key: str(exc)}``.
    context_key: str | None = None
    #: Pass the exception's own ``context`` attribute through (NotFoundError).
    exc_context: bool = False


#: Exceptions whose problem mapping is a constant shape — the owned-exception
#: analogue of ``ProblemError``'s self-describing dispatch, for types this
#: package does not own. Registered per-type (a closure each), so Starlette's
#: MRO dispatch keeps the same specificity the eight hand-written handlers
#: had: ``UnknownProjectError``/``UnknownSnapshotError`` win over the generic
#: ``NotFoundError`` mapping exactly as before.
_STATIC_PROBLEMS: dict[type[Exception], _StaticProblem] = {
    UnknownProjectError: _StaticProblem(
        404, "not_found", "Project not found", context_key="project_id"
    ),
    UnknownSnapshotError: _StaticProblem(
        404, "not_found", "Snapshot not found", context_key="snapshot_id"
    ),
    NotFoundError: _StaticProblem(
        404, "not_found", "Resource not found", exc_context=True
    ),
    # v1 only supports a subset of ProjectConfig; the resolver rejects the
    # rest with a clear code so the SPA can render "not yet supported".
    UnresolvableConfigError: _StaticProblem(
        400, "unresolvable_config", "Project config cannot be applied in v1"
    ),
    InvalidCursorError: _StaticProblem(
        400,
        "invalid_cursor",
        "Invalid cursor",
        detail="The page_token could not be decoded; re-issue without it.",
    ),
    UnsupportedCursorVersionError: _StaticProblem(
        400,
        "cursor_version_unsupported",
        "Cursor version unsupported",
        detail=(
            "Cursor was issued by an older API release; re-issue without page_token."
        ),
        context_key="version",
    ),
    YamlParseError: _StaticProblem(
        400, "yaml_parse_error", "Could not parse YAML body"
    ),
    # Parse failure and schema failure both map to 400 deliberately — see
    # ``validation_handler``.
    JsonParseError: _StaticProblem(
        400, "request_validation_failed", "Request body is not valid JSON"
    ),
}


def _static_problem_handler(
    spec: _StaticProblem,
) -> Callable[[Request, Exception], Awaitable[JSONResponse]]:
    async def handler(request: Request, exc: Exception) -> JSONResponse:
        context: dict[str, Any] | None = None
        if spec.context_key is not None:
            context = {spec.context_key: str(exc)}
        elif spec.exc_context:
            context = getattr(exc, "context", None) or None
        return _problem(
            request,
            status=spec.status,
            code=spec.code,
            title=spec.title,
            detail=spec.detail if spec.detail is not None else str(exc),
            context=context,
        )

    return handler


def register_static_problem_handlers(app: Any) -> None:
    """Attach one closure per ``_STATIC_PROBLEMS`` entry (see the table note)."""
    for exc_type, spec in _STATIC_PROBLEMS.items():
        app.add_exception_handler(exc_type, _static_problem_handler(spec))


async def project_in_use_handler(request: Request, exc: Exception) -> JSONResponse:
    """409 for a project that is busy — naming *what* is busy.

    The detail used to be a fixed sentence about "a run in progress", whichever
    of the guards had fired. That was actively misleading when the thing holding
    the project was an apply worker's file lease, or a stale row, and left the
    operator nothing to act on. ``reason`` carries the specific answer (a named
    workflow and phase, or the lease holder's PID and age); the sentence falls
    back to the generic phrasing only when nothing more specific is known.

    ``code`` stays ``conflict``: it is the stable machine-readable contract the
    SPA and the e2e tests already read, and this change is about the human half.
    """
    assert isinstance(exc, ProjectInUseError)
    reason = exc.reason or "the project is in use"
    return _problem(
        request,
        status=409,
        code="conflict",
        title="Project busy",
        detail=(
            f"This operation (delete, reset, or cleanup) cannot proceed: "
            f"{reason}. Wait for it to finish, or cancel it first."
        ),
        context={"project_id": str(exc), "reason": exc.reason or None},
    )


async def storage_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Safety net for typed ``StorageError`` subclasses without a more specific
    handler (precondition_failed, dependency_cycle, duplicate_run, …). Without
    it they fall through to the 500 catch-all, discarding their own
    ``status``/``code``/``context`` — e.g. a 409 codename collision or a 422
    indicator-cycle would surface as an opaque 500. The more-specific handlers
    registered above still win by MRO (Starlette walks the exception's
    ``__mro__``); this only catches the rest."""
    assert isinstance(exc, StorageError)
    return _problem(
        request,
        status=exc.status,
        code=exc.code,
        title=exc.code.replace("_", " ").title(),
        detail=str(exc),
        context=exc.context or None,
    )


async def validation_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ValidationError)
    # v1 DELIBERATELY maps both "body is unparseable" (JsonParseError /
    # YamlParseError) and "body parses but violates the schema" (this Pydantic
    # ValidationError) to 400, not 422. Rationale: the frontend treats every
    # client-side input error as one "fix your input" surface (problemMessage
    # doesn't branch on status), and the actionable detail is in
    # ``context.errors`` either way. The distinction is carried by ``code``
    # (request_validation_failed vs *_parse_error), not the status. Revisit if a
    # client ever needs to branch syntactic-vs-semantic on status alone.
    return _problem(
        request,
        status=400,
        code="request_validation_failed",
        title="Request validation failed",
        detail="The request body did not validate against the expected schema.",
        # include_context=False drops the raw exception object that custom
        # validators put in ``ctx`` (e.g. a ValueError) — it isn't JSON
        # serializable and would otherwise 500. ``msg`` already carries the text.
        # Raw configuration values can contain private URLs and credentials.
        context={
            "errors": exc.errors(
                include_url=False, include_context=False, include_input=False
            )
        },
    )


#: ``field_error``'s "no input given", so an error that names none has no key.
_NO_INPUT: Any = object()


def field_error(
    loc: tuple[str, ...], msg: str, input: Any = _NO_INPUT
) -> RequestValidationError:
    """One field a route refused by its own check, raised as FastAPI's own
    validation is, so it answers the same 400 as a schema failure."""
    error: dict[str, Any] = {"type": "value_error", "loc": loc, "msg": msg}
    if input is not _NO_INPUT:
        error["input"] = input
    return RequestValidationError([error])


async def request_validation_handler(request: Request, exc: Exception) -> JSONResponse:
    """FastAPI-raised validation failures (typed body/query/path params) in the
    same RFC 9457 shape as the manual-parse routes — without this, a declared
    body param or an out-of-range query param surfaces FastAPI's default 422
    format, breaking the one-error-shape contract of ``17_API_DESIGN.md``."""
    assert isinstance(exc, RequestValidationError)
    return _problem(
        request,
        status=400,
        code="request_validation_failed",
        title="Request validation failed",
        detail="The request did not validate against the expected schema.",
        # Keep only the always-serializable fields — ``ctx``/``input`` can
        # carry raw exception objects or bytes, which would 500 the handler.
        context={
            "errors": [
                {"type": e["type"], "loc": list(map(str, e["loc"])), "msg": e["msg"]}
                for e in exc.errors()
            ]
        },
    )


#: Code and title of a status raised as a bare ``HTTPException``, which carries
#: neither. Fixed text, not ``HTTPStatus.phrase``: Python 3.13 renamed 422
#: "Unprocessable Content", so a derived code would change with the interpreter.
HTTP_EXCEPTION_PROBLEMS: dict[int, tuple[str, str]] = {
    404: ("not_found", "Resource not found"),
    405: ("method_not_allowed", "Method not allowed"),
    422: ("unprocessable_content", "Request cannot be processed"),
}


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Starlette's and FastAPI's ``HTTPException`` in the same RFC 9457 shape.

    Starlette raises it itself — 405 for a method a path does not serve, 404 for
    a path nothing serves — and a route may raise one. FastAPI's default answer
    is ``{"detail": ...}`` as plain JSON, a second error shape. The status and
    headers (``Allow`` on a 405) are kept; a string detail is kept as the
    detail."""
    assert isinstance(exc, StarletteHTTPException)
    # A status with no entry is ``http_<status>``, so its code is still stable.
    code, title = HTTP_EXCEPTION_PROBLEMS.get(
        exc.status_code, (f"http_{exc.status_code}", "Request failed")
    )
    detail = exc.detail if isinstance(exc.detail, str) and exc.detail else title
    return _problem(
        request,
        status=exc.status_code,
        code=code,
        title=title,
        detail=detail,
        extra_headers=dict(exc.headers) if exc.headers else None,
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Sanitized 500 — full traceback lands in the log only."""
    from ghsci.api.middleware.security import apply_security_headers

    request_id = getattr(request.state, "request_id", "unknown")
    _log.exception(
        "unhandled exception in %s %s (request_id=%s)",
        request.method,
        request.url.path,
        request_id,
        exc_info=exc,
        extra={
            "request_id": request_id,
            "trace_id": getattr(request.state, "trace_id", None),
        },
    )
    response = _problem(
        request,
        status=500,
        code="internal_error",
        title="Internal server error",
        detail=f"An unexpected error occurred. Reference: {request_id}.",
    )
    # Starlette's outer error handler runs outside user middleware.
    apply_security_headers(
        response.headers,
        path=request.url.path,
        status_code=500,
        docs_enabled=request.app.docs_url is not None,
    )
    return response
