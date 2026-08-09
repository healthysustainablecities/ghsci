"""Tier 1 — the template catalog and its sandbox rules."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.settings.examples import las_palmas_template
from ghsci.templates import (
    PROJECT_TEMPLATES,
    ProjectTemplate,
    TemplateValidationError,
    get_template,
    validate_template,
)


def _template(**overrides: object) -> ProjectTemplate:
    base = {
        "id": "probe",
        "version": "1",
        "name": "Probe",
        "description": "d",
        "config": las_palmas_template(),
        "estimated_runtime_minutes": 1,
        "estimated_storage_gb": 1.0,
    }
    return ProjectTemplate.model_validate({**base, **overrides})


def _with_region_path(path: str) -> ProjectTemplate:
    config = las_palmas_template().model_dump(mode="json", by_alias=True)
    config["region"]["path"] = path
    return _template(config=config)


@pytest.mark.unit
def test_the_shipped_catalog_validates() -> None:
    """Validation runs at import, so this only fails if someone loosens it."""

    assert PROJECT_TEMPLATES
    for template in PROJECT_TEMPLATES:
        validate_template(template)


@pytest.mark.unit
def test_lookup_is_by_id() -> None:
    assert get_template("las-palmas") is PROJECT_TEMPLATES[0]
    assert get_template("does-not-exist") is None


@pytest.mark.unit
def test_hash_covers_the_config_and_nothing_else() -> None:
    """The hash is what a client approves before instantiating, so it must move
    when the config moves — and only then."""

    original = PROJECT_TEMPLATES[0]
    renamed = original.model_copy(update={"name": "Renamed"})
    assert renamed.config_hash == original.config_hash

    changed = las_palmas_template().model_dump(mode="json", by_alias=True)
    changed["name"] = "Somewhere else"
    assert _template(config=changed).config_hash != original.config_hash


@pytest.mark.unit
@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("/var/data/region.geojson", "absolute filesystem paths"),
        ("C:\\data\\region.geojson", "absolute filesystem paths"),
        ("uploads/u/abc/region.geojson", "user's uploads"),
        ("upload://abc/region.geojson", "not addressable"),
        ("artifact://run/1/region.geojson", "not addressable"),
        ("diagnostic://run/1.json", "not addressable"),
        ("file:///etc/passwd", "not addressable"),
        ("https://example.org/region.geojson", "must ship with it"),
        ("s3://bucket/region.geojson", "must ship with it"),
        ("package://ghsci.other/region.geojson", "must ship with it"),
    ],
)
def test_a_template_cannot_reach_outside_the_package(path: str, reason: str) -> None:
    with pytest.raises(TemplateValidationError, match=reason):
        validate_template(_with_region_path(path))


@pytest.mark.unit
def test_provenance_urls_are_not_locators() -> None:
    """``sources.*.metadata`` carries DOIs and publisher URLs. Banning those
    would mean a template could not cite its own data — the package-only rule
    is about what the loader FETCHES."""

    validate_template(PROJECT_TEMPLATES[0])
    config = las_palmas_template().model_dump(mode="json", by_alias=True)
    assert config["sources"]["population"]["metadata"]["source_url"].startswith("http")

    # A provenance field cannot name the build machine either, but that one is
    # foreclosed a layer earlier: `source_url` is a URL type, so a bare
    # filesystem path fails schema validation before this check is reached.
    config["sources"]["population"]["metadata"]["source_url"] = "/mnt/build/pop.tif"
    with pytest.raises(ValidationError, match="valid URL"):
        _template(config=config)

    # The free-text citation alongside it has no such type, so it IS this
    # check's job.
    config = las_palmas_template().model_dump(mode="json", by_alias=True)
    config["sources"]["gtfs"][0]["metadata"]["citations"] = ["/mnt/build/feed.zip"]
    with pytest.raises(TemplateValidationError, match="absolute filesystem paths"):
        validate_template(_template(config=config))


@pytest.mark.unit
def test_credentials_are_refused_wherever_they_appear() -> None:
    config = las_palmas_template().model_dump(mode="json", by_alias=True)
    config["sources"]["population"]["params"]["api_key"] = "sk-live-1234"
    with pytest.raises(TemplateValidationError, match="no credentials"):
        validate_template(_template(config=config))
