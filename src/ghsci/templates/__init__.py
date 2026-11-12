"""Project templates — catalog entries in code, never projects in a database.

A template is a frozen ``ProjectConfig`` plus what a visitor needs to decide
whether to run it. It is **not** a project row (21_MULTI_USER.md §6.4):

* nothing squats a codename, so no user is silently renamed ``las-palmas_2``
  over a project they cannot see;
* the catalog cannot drift from the code, because it *is* the code;
* an existing member sees a new template on the next page load — the list is
  computed, never seeded, so there is no backfill and no migration.

The built-in example is *also* a project row, by a separate mechanism:
``ghsci.api.builtin_examples`` seeds an unowned fixture from the same factory
and gives every new account its own copy.

Anonymous visitors may read a template and its static preview. Running one
requires authentication and **instantiates a new private project** — the two
are separate, explicit steps, and opening a template materializes nothing.

``PROJECT_TEMPLATES`` is the extension point: append an entry and it is served,
instantiable and validated with no other change. Validation runs at import, so
a template that could reach outside its sandbox fails the process at startup
rather than at the first instantiation.
"""

from __future__ import annotations

import re
from functools import cached_property
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ghsci._hashing import canonical_digest
from ghsci.settings.examples import las_palmas_template
from ghsci.settings.project_config import ProjectConfig

#: The only source scheme a template may reference. Everything a template needs
#: ships inside the package, so any other scheme is either a network dependency
#: we cannot promise or a path outside the sandbox.
ALLOWED_LOCATOR_PREFIX = "package://ghsci.loaders.data/"

_ABSOLUTE_PATH = re.compile(r"^(/|[A-Za-z]:[\\/]|\\\\)")
_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://")
_CREDENTIAL_KEYS = re.compile(
    r"(password|secret|token|api_?key|credential|access_key)", re.IGNORECASE
)
_FORBIDDEN_SCHEMES = frozenset({"artifact", "diagnostic", "upload", "file"})


class TemplateValidationError(ValueError):
    """A template could reference something outside its sandbox. Raised at
    import, so the process refuses to start rather than serving it."""


class ProjectTemplate(BaseModel):
    """A catalog entry. Immutable, and identified by ``id`` + ``version``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1)
    #: Bumped whenever ``config`` changes. A client that approved one version
    #: and instantiates against another gets 409, never a silent substitution.
    version: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    config: ProjectConfig
    #: The static preview is NOT a field here. It is generated, checked in and
    #: described by its own manifest (``ghsci.templates.preview``), so a
    #: template cannot claim a picture it does not have and the drift check has
    #: exactly one thing to compare.
    #:
    #: Declared, not measured — an order-of-magnitude expectation so a visitor
    #: knows this is minutes-and-gigabytes work before they start it.
    estimated_runtime_minutes: int = Field(gt=0)
    estimated_storage_gb: float = Field(gt=0)

    @cached_property
    def config_hash(self) -> str:
        """Hash of the template BEFORE personalization.

        The instantiated project's config differs by name and codename, so this
        is not the created project's own hash — that one is recorded when its
        first snapshot is frozen.

        Cached because the model is frozen and the catalog is module-level
        constants: as a plain property this serialized and digested the whole
        config twice per request — once for the summary, once for the ETag — on
        a PUBLIC unauthenticated endpoint.
        """

        return canonical_digest(self.config.model_dump(mode="json", by_alias=True))


def _walk(value: Any, path: str = "") -> list[tuple[str, str]]:
    """Every string in the config, with the key path that reached it."""

    if isinstance(value, dict):
        return [
            item
            for key, child in value.items()
            for item in _walk(child, f"{path}.{key}" if path else str(key))
        ]
    if isinstance(value, list):
        return [
            item
            for index, child in enumerate(value)
            for item in _walk(child, f"{path}[{index}]")
        ]
    if isinstance(value, str):
        return [(path, value)]
    return []


def _is_provenance(key_path: str) -> bool:
    """Whether this value is a citation rather than something the loader fetches.

    ``sources.*.metadata`` carries DOIs, publisher URLs and citation strings —
    descriptive text a template SHOULD have. ``params.source_path`` and
    ``region.path`` are locators the loader resolves, and those are what the
    package-only rule exists to constrain. Treating the two alike would either
    ban legitimate provenance or wave through a network fetch at run time.
    """

    return f".{key_path}.".find(".metadata.") >= 0


def validate_template(template: ProjectTemplate) -> None:
    """Refuse a template that could reach outside the package.

    Deliberately a scan of the serialized config rather than a checklist of
    known fields: a new config section must not silently escape the rule by
    virtue of being new.
    """

    for key_path, value in _walk(
        template.config.model_dump(mode="json", by_alias=True)
    ):
        where = f"template {template.id!r} at {key_path or '<root>'}"
        if _CREDENTIAL_KEYS.search(key_path) and value:
            raise TemplateValidationError(f"{where}: templates carry no credentials")
        if not value:
            continue
        if _ABSOLUTE_PATH.match(value):
            # An absolute path is release-local at best and an escape at worst;
            # it also hashes differently on every install. Not exempted for
            # provenance: a citation naming a build machine's filesystem is a
            # leak, not a citation.
            raise TemplateValidationError(
                f"{where}: absolute filesystem paths are not portable"
            )
        if "uploads/" in value.replace("\\", "/"):
            raise TemplateValidationError(
                f"{where}: a template cannot reference a user's uploads"
            )
        match = _SCHEME.match(value)
        if match is None:
            continue
        scheme = match.group(1).lower()
        if scheme in _FORBIDDEN_SCHEMES:
            raise TemplateValidationError(
                f"{where}: {scheme}:// is not addressable from a template"
            )
        if _is_provenance(key_path):
            continue
        if not value.startswith(ALLOWED_LOCATOR_PREFIX):
            raise TemplateValidationError(
                f"{where}: a template's inputs must ship with it — only "
                f"{ALLOWED_LOCATOR_PREFIX} locators are allowed, got {scheme}://"
            )


LAS_PALMAS = ProjectTemplate(
    id="las-palmas",
    # v2: identity moved off `las-palmas-example`. The codename is part of
    # `config_hash`, so this bump is mandatory — a client holding v1 gets a 409
    # rather than a project named after a fixture that no longer exists.
    # v3: the population source gained an explicit `value_semantics="count"`.
    # Without it the default `metric_regular` aggregation failed params
    # validation, so v2 could be instantiated but never run; the config is part
    # of `config_hash`, so the same bump rule applies.
    # v4: `sample_points.origin_pop_threshold` became OFF by default, so this
    # example now states it explicitly to keep reproducing the published
    # population-gated origin set. Same bump rule.
    # v5: `region.buffer_m` dropped from 5000 m to the 1600 m default. Same
    # bump rule.
    # v6: the legacy GHSCI 4.16 method and its 100 m population grid, the new
    # project defaults. Same bump rule.
    # v7: the project description says the map is the latest OpenStreetMap
    # extract, so the figures move with it. Same bump rule.
    # v8: the GHSCI method on the canonical grid, the project defaults again
    # (ADR 0021). Same bump rule.
    version="8",
    name="Las Palmas de Gran Canaria",
    description=(
        "A complete worked example — published boundary, population raster and "
        "transit feed, all bundled; the street map is the latest OpenStreetMap "
        "extract, fetched when the data are prepared."
    ),
    config=las_palmas_template(),
    estimated_runtime_minutes=45,
    estimated_storage_gb=3.0,
)

#: The catalog. Order is the display order.
PROJECT_TEMPLATES: tuple[ProjectTemplate, ...] = (LAS_PALMAS,)

_BY_ID = {template.id: template for template in PROJECT_TEMPLATES}
if len(_BY_ID) != len(PROJECT_TEMPLATES):
    raise TemplateValidationError("duplicate template id in PROJECT_TEMPLATES")

for _template in PROJECT_TEMPLATES:
    validate_template(_template)


def get_template(template_id: str) -> ProjectTemplate | None:
    return _BY_ID.get(template_id)


__all__ = [
    "ALLOWED_LOCATOR_PREFIX",
    "PROJECT_TEMPLATES",
    "ProjectTemplate",
    "TemplateValidationError",
    "get_template",
    "validate_template",
]
