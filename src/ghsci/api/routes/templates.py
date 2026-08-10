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

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from ghsci.api.auth_dependencies import require_session
from ghsci.api.dependencies import DbGateDep, require_shared_maintenance_lease
from ghsci.api.errors import (
    ApiRouteNotFoundError,
    InstantiationRequiresIdentityError,
)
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
    idempotency_key: str = Field(min_length=8, max_length=200)


class InstantiateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    codename: str
    name: str


def _summary_fields(template: ProjectTemplate) -> dict[str, Any]:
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


def _etag(template: ProjectTemplate) -> str:
    # Keyed on version AND content: a version bump without a content change
    # still invalidates, and a content change that forgot the bump does too.
    return f'W/"{template.id}-{template.version}-{template.config_hash[:16]}"'


def _cacheable(response: Response, template: ProjectTemplate) -> None:
    response.headers["ETag"] = _etag(template)
    response.headers["Cache-Control"] = "public, max-age=300"
    response.headers["X-Content-Type-Options"] = "nosniff"


@router.get("", status_code=status.HTTP_200_OK)
async def list_templates(response: Response) -> list[TemplateSummary]:
    """PUBLIC. The catalog, computed from code — never read from a database.

    That is why an existing member sees a new template on the next page load
    with no seeding step, and why no row can squat a codename.
    """

    response.headers["Cache-Control"] = "public, max-age=300"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return [
        TemplateSummary(**_summary_fields(template))
        for template in PROJECT_TEMPLATES[:_MAX_TEMPLATES]
    ]


@router.get("/{template_id}", status_code=status.HTTP_200_OK)
async def get_template_detail(template_id: str, response: Response) -> TemplateDetail:
    """PUBLIC. Inspecting a template creates nothing and computes nothing."""

    template = get_template(template_id)
    if template is None:
        raise ApiRouteNotFoundError(f"no template {template_id!r}")
    _cacheable(response, template)
    return TemplateDetail(**_summary_fields(template), settings=_settings(template))


@router.get("/{template_id}/preview.svg", status_code=status.HTTP_200_OK)
async def get_template_preview(template_id: str) -> Response:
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
    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={
            "ETag": etag,
            "Cache-Control": "public, max-age=86400, immutable",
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
)
async def instantiate_template(
    template_id: str,
    body: InstantiateBody,
    request: Request,
    gate: DbGateDep,
    identity: Annotated[Any, Depends(require_session)],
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

    service = TemplateInstantiationService(
        backend=request.app.state.backend,
        control_plane=getattr(request.app.state, "control_plane", None),
    )

    def _instantiate() -> InstantiateResponse:
        record = service.instantiate(
            template,
            owner_id=str(identity.user.id),
            project_name=body.project_name,
            idempotency_key=body.idempotency_key,
            approved_version=body.template_version,
            approved_hash=body.template_hash,
        )
        return InstantiateResponse(
            project_id=str(record.id), codename=record.codename, name=record.name
        )

    return await gate.run(_instantiate, label="templates:instantiate")
