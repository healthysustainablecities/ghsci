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
from ghsci.api.dependencies import DbGateDep
from ghsci.api.errors import (
    ApiRouteNotFoundError,
    InstantiationRequiresIdentityError,
)
from ghsci.api.template_instantiation import TemplateInstantiationService
from ghsci.templates import PROJECT_TEMPLATES, ProjectTemplate, get_template

router = APIRouter(prefix="/api/v1/templates", tags=["templates"])

#: Bounds what an anonymous caller can ask us to serialize. The catalog is
#: small and in memory, so this is a contract statement rather than a limit
#: anything is near.
_MAX_TEMPLATES = 50


class TemplatePreviewOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    image: str
    alt: str
    headline_indicators: list[dict[str, str | None]] = Field(default_factory=list)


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
    preview = None
    if template.preview is not None:
        preview = TemplatePreviewOut(
            image=template.preview.image,
            alt=template.preview.alt,
            headline_indicators=[
                indicator.model_dump()
                for indicator in template.preview.headline_indicators
            ],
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
    config = template.config
    settings = {
        "country": str(getattr(config, "country", "") or ""),
        "year": str(getattr(config, "year", "") or ""),
        "crs": str(getattr(getattr(config, "crs", None), "srid", "") or ""),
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


@router.post(
    "/{template_id}/instantiate",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_session)],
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
