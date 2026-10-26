"""``/api/v1/templates`` — the public catalog, and authenticated instantiation.

The only public, non-health surface in the API. Two GETs serve code, never
project data: a template is a frozen ``ProjectConfig`` in the package, so there
is no project, result, tile, layer or workflow endpoint behind it and nothing
here can be made to compute.

``POST /{id}/instantiate`` is authenticated and creates a private, user-owned
project. It starts **no workflow** — running is a separate confirmation, on a
project the user then owns.
"""

from __future__ import annotations

from functools import cache
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from ghsci._hashing import canonical_digest
from ghsci.api.auth_dependencies import require_session
from ghsci.api.dependencies import DbGateDep, require_shared_maintenance_lease
from ghsci.api.errors import (
    ApiRouteNotFoundError,
    InstantiationRequiresIdentityError,
)
from ghsci.api.etag import etag_matches
from ghsci.api.idempotency import require_idempotency_key
from ghsci.api.openapi import content, problem_responses
from ghsci.api.template_instantiation import TemplateInstantiationService
from ghsci.templates import PROJECT_TEMPLATES, ProjectTemplate, get_template
from ghsci.templates.preview import load_image, load_manifest

router = APIRouter(prefix="/api/v1/templates", tags=["templates"])

#: Bounds what an anonymous caller can ask us to serialize. The catalog is
#: small and in memory, so this is a contract statement rather than a limit
#: anything is near.
_MAX_TEMPLATES = 50


class TemplatePreviewOut(BaseModel):
    """What the client needs to show the preview, not how it was made.

    ``image`` is a URL rather than inlined markup: the asset is immutable and
    strongly cacheable, and a 29 KB SVG in every catalog response would be paid
    for on each poll. ``alt`` is required — the preview is the main content of
    the landing page, and a screen-reader user gets nothing else.
    """

    model_config = ConfigDict(extra="forbid")

    image: str
    alt: str
    width: int
    height: int
    #: Empty until a real run produces real numbers. Plausible-looking figures
    #: on the page a visitor decides from would be worse than an empty panel.
    headline_indicators: list[dict[str, str]] = Field(default_factory=list)
    #: Only set if a basemap is ever rendered underneath; today there is none,
    #: which is why there is no tile provider to attribute.
    basemap_attribution: str | None = None


class TemplateSummary(BaseModel):
    """Public DTO. Deliberately NOT a serialized ``ProjectConfig``.

    A template's config names bundled data locators and dataset provenance; the
    catalog page needs none of it, and an anonymous endpoint should hand out
    exactly what it needs to. ``version`` and ``config_hash`` are here because
    the client must send them back to instantiate — that round trip is what
    turns "the template changed while you were reading it" into a 409 instead
    of a silent substitution.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    version: str
    name: str
    description: str
    config_hash: str
    #: Enough to tell WHICH place a template's name refers to — "Las Palmas de
    #: Gran Canaria" alone does not distinguish the city from the island or the
    #: province, nor this year's study from another. Carried on the SUMMARY
    #: rather than left to ``TemplateDetail.settings`` so a catalog of N
    #: templates costs one request: a card fetching its own detail would be an
    #: N+1 on a public, unauthenticated endpoint. Optional — a template need not
    #: pin either.
    country_code: str | None = None
    target_year: int | None = None
    estimated_runtime_minutes: int
    estimated_storage_gb: float
    preview: TemplatePreviewOut | None = None


class TemplateDetail(TemplateSummary):
    """The summary plus the settings a visitor may inspect before running.

    Settings are presented, not handed over as config: a flat, display-oriented
    projection, so adding a field to ``ProjectConfig`` cannot silently widen
    what an anonymous caller sees.
    """

    model_config = ConfigDict(extra="forbid")

    settings: dict[str, str]


class InstantiateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_name: str = Field(min_length=1, max_length=200)
    #: What the client approved. A mismatch with the live template is a 409.
    template_version: str = Field(min_length=1, max_length=64)
    template_hash: str = Field(min_length=1, max_length=128)
    # The idempotency key rides the Idempotency-Key HEADER (api/idempotency.py
    # is the one convention for every idempotent surface), not a body field.


class InstantiateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    codename: str
    name: str


def _summary_fields(template: ProjectTemplate) -> dict[str, Any]:
    # NOT `@cache`d directly: `ProjectTemplate` is frozen but its `config` field
    # is a mutable `ProjectConfig`, so pydantic's generated `__hash__` raises
    # `TypeError: unhashable type`. The caching lives one level up, on `_catalog`
    # and `_detail`, keyed on the template id.
    config = template.config.model_dump(mode="json", by_alias=True)
    manifest = load_manifest(template.id)
    preview = None
    if manifest is not None:
        preview = TemplatePreviewOut(
            image=f"/api/v1/templates/{template.id}/preview.svg",
            alt=manifest.alt,
            width=manifest.width,
            height=manifest.height,
            headline_indicators=[dict(item) for item in manifest.headline_indicators],
            basemap_attribution=manifest.basemap_attribution,
        )
    return {
        "id": template.id,
        "version": template.version,
        "name": template.name,
        "description": template.description,
        "config_hash": template.config_hash,
        "country_code": (config.get("country") or {}).get("code") or None,
        "target_year": config.get("target_year"),
        "estimated_runtime_minutes": template.estimated_runtime_minutes,
        "estimated_storage_gb": template.estimated_storage_gb,
        "preview": preview,
    }


def _settings(template: ProjectTemplate) -> dict[str, str]:
    """A small, display-oriented projection of the config.

    Read from the SERIALIZED config, not from attributes: `getattr` guessing at
    field names silently produced `code='ES'` — a stringified pydantic model —
    for the country, and empty strings for two fields that do not exist under
    those names. Anything missing is omitted rather than shown blank.
    """

    config = template.config.model_dump(mode="json", by_alias=True)
    region = config.get("region") or {}
    buffer_m = region.get("buffer_m")
    settings = {
        "Country": str((config.get("country") or {}).get("code") or ""),
        "Target year": str(config.get("target_year") or ""),
        "Study area buffer": f"{int(buffer_m):,} m" if buffer_m else "",
    }
    return {key: value for key, value in settings.items() if value}


#: Revalidate every time rather than go quiet for a while. `max-age=300` sat
#: here and did what it says: for five minutes the browser did not ask, so a
#: catalog that gained a field served the OLD body from disk cache and the new
#: field rendered as `undefined`. `no-cache` still lets the client STORE the
#: response — it just has to ask before reusing it, which the ETag answers with
#: a 304 and no body. The catalog is a handful of KB computed from constants;
#: the round trip is the cheap half of this.
_REVALIDATE = "public, no-cache"


def _etag(template: ProjectTemplate) -> str:
    # Keyed on version AND content: a version bump without a content change
    # still invalidates, and a content change that forgot the bump does too.
    return f'W/"{template.id}-{template.version}-{template.config_hash[:16]}"'


@cache
def _catalog() -> tuple[tuple[TemplateSummary, ...], str]:
    """The public catalog and its ETag, built once per process.

    ``PROJECT_TEMPLATES`` is frozen module state and previews are checked-in
    files, so this is constant. Building it per request re-serialized every
    template's full ``ProjectConfig`` (``_summary_fields`` reads the dumped
    config) on an UNAUTHENTICATED endpoint — the exact cost ``config_hash``'s
    ``cached_property`` exists to avoid, reintroduced one level up.

    The ETag digests the SERIALIZED SUMMARIES, not the templates. Keying it on
    id+version+config_hash would have been the bug this replaces: adding
    ``country_code``/``target_year`` to the DTO changed the response body while
    every template's content stayed identical, so a version-keyed tag would have
    handed revalidating clients a 304 and the stale payload. Digesting what is
    actually sent cannot drift from it.
    """

    summaries = tuple(
        TemplateSummary(**_summary_fields(template))
        for template in PROJECT_TEMPLATES[:_MAX_TEMPLATES]
    )
    digest = canonical_digest([s.model_dump(mode="json") for s in summaries])
    return summaries, f'W/"catalog-{digest[:16]}"'


@cache
def _detail(template_id: str) -> TemplateDetail:
    """One template's public detail, built once. Keyed on the id, which is
    unique across ``PROJECT_TEMPLATES`` (enforced at import)."""

    template = get_template(template_id)
    if template is None:  # pragma: no cover - callers check first
        raise ApiRouteNotFoundError(f"no template {template_id!r}")
    return TemplateDetail(**_summary_fields(template), settings=_settings(template))


def _unchanged(request: Request, etag: str) -> bool:
    """Whether ``If-None-Match`` covers this ETag: a list, ``*``, compared
    weakly, so a client that echoed back a bare ``"…"`` for our ``W/"…"``
    still matches (``etag.etag_matches``)."""

    return etag_matches(request.headers.get("if-none-match"), etag)


def _cacheable(response: Response, etag: str) -> None:
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = _REVALIDATE
    response.headers["X-Content-Type-Options"] = "nosniff"


def _not_modified(etag: str) -> Response:
    """A 304 carries no body, but must repeat the validators."""

    return Response(
        status_code=status.HTTP_304_NOT_MODIFIED,
        headers={"ETag": etag, "Cache-Control": _REVALIDATE},
    )


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    # Pinned explicitly: the handler may return a bare 304 `Response`, and
    # without this the generated OpenAPI (and `schema.d.ts` from it) would widen
    # the success schema to match the union.
    response_model=list[TemplateSummary],
    responses={304: {"description": "Catalog unchanged since the client's ETag"}},
)
async def list_templates(
    request: Request, response: Response
) -> list[TemplateSummary] | Response:
    """PUBLIC. The catalog, computed from code — never read from a database.

    That is why an existing member sees a new template on the next page load
    with no seeding step, and why no row can squat a codename.
    """

    summaries, etag = _catalog()
    if _unchanged(request, etag):
        return _not_modified(etag)
    _cacheable(response, etag)
    return list(summaries)


@router.get(
    "/{template_id}",
    status_code=status.HTTP_200_OK,
    response_model=TemplateDetail,
    responses={
        304: {"description": "Template unchanged since the client's ETag"},
        **problem_responses(404),
    },
)
async def get_template_detail(
    template_id: str, request: Request, response: Response
) -> TemplateDetail | Response:
    """PUBLIC. Inspecting a template creates nothing and computes nothing."""

    template = get_template(template_id)
    if template is None:
        raise ApiRouteNotFoundError(f"no template {template_id!r}")
    etag = _etag(template)
    if _unchanged(request, etag):
        return _not_modified(etag)
    _cacheable(response, etag)
    return _detail(template_id)


@router.get(
    "/{template_id}/preview.svg",
    status_code=status.HTTP_200_OK,
    response_class=Response,
    responses={
        200: content("image/svg+xml"),
        304: {"description": "Preview unchanged since the client's ETag"},
        **problem_responses(404),
    },
)
async def get_template_preview(template_id: str, request: Request) -> Response:
    """PUBLIC. The checked-in preview image.

    Generated at build time and served verbatim — nothing is rendered on
    request, because anonymous computation is forbidden. Immutable for a given
    template version, so it carries a strong ETag and a long cache lifetime;
    the manifest's config hash is what a regeneration changes.
    """

    template = get_template(template_id)
    if template is None:
        raise ApiRouteNotFoundError(f"no template {template_id!r}")
    manifest = load_manifest(template_id)
    svg = load_image(template_id)
    if svg is None or manifest is None:
        raise ApiRouteNotFoundError(f"template {template_id!r} ships no preview")
    # Keyed on the MANIFEST, not the template. Regenerating the image without
    # touching the template — a renderer change, which is exactly what
    # `renderer_version` exists for — leaves the template's ETag identical, and
    # with `immutable` every client keeps the stale picture for a day. Found by
    # looking at the page after changing the renderer and seeing the old one.
    etag = (
        f'"{manifest.template_id}-{manifest.template_config_hash[:16]}'
        f'-r{manifest.renderer_version}-{manifest.bytes}"'
    )
    cache_control = "public, max-age=86400, immutable"
    if _unchanged(request, etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={"ETag": etag, "Cache-Control": cache_control},
        )
    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={
            "ETag": etag,
            "Cache-Control": cache_control,
            "X-Content-Type-Options": "nosniff",
            # The image is inert (no script, no external refs), but it is served
            # from the API origin, so say so rather than relying on that.
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        },
    )


@router.post(
    "/{template_id}/instantiate",
    status_code=status.HTTP_201_CREATED,
    # Authentication resolves first, so an anonymous request never acquires
    # project-mutation admission. The shared lease then prevents account
    # deletion/reset from enumerating projects while this creates a new one.
    dependencies=[
        Depends(require_session),
        Depends(require_shared_maintenance_lease),
    ],
    # 422: the Idempotency-Key was used before for a different instantiation.
    responses=problem_responses(404, 409, 422),
)
async def instantiate_template(
    template_id: str,
    body: InstantiateBody,
    request: Request,
    gate: DbGateDep,
    identity: Annotated[Any, Depends(require_session)],
    idempotency_key_header: Annotated[
        str | None, Header(alias="Idempotency-Key")
    ] = None,
) -> InstantiateResponse:
    """AUTHENTICATED. Create a private project from a template.

    Starts no workflow: the user confirms instantiation, opens the project they
    now own, and confirms again to run it.
    """

    template = get_template(template_id)
    if template is None:
        raise ApiRouteNotFoundError(f"no template {template_id!r}")
    if identity is None:
        # `require_session` yields None in `disabled` mode rather than 401.
        # There is no owner to stamp, and an unowned project is invisible to
        # everyone once auth is enabled — refuse instead of creating one.
        raise InstantiationRequiresIdentityError

    idempotency_key = require_idempotency_key(idempotency_key_header)
    service = TemplateInstantiationService(
        backend=request.app.state.backend,
        control_plane=getattr(request.app.state, "control_plane", None),
    )

    def _instantiate() -> InstantiateResponse:
        record = service.instantiate(
            template,
            owner_id=str(identity.user.id),
            project_name=body.project_name,
            idempotency_key=idempotency_key,
            approved_version=body.template_version,
            approved_hash=body.template_hash,
        )
        return InstantiateResponse(
            project_id=str(record.id), codename=record.codename, name=record.name
        )

    return await gate.run(_instantiate, label="templates:instantiate")
