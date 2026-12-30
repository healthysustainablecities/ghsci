"""Tier 2 — ``ProjectConfig`` codename + custom-source validation."""

from __future__ import annotations

import pytest
import yaml
from pydantic import ValidationError

from ghsci.settings import (
    CountryReference,
    CRSReference,
    MetricCRS,
    ProjectConfig,
    RegionFromPlace,
    SourceSelection,
)
from ghsci.testing import make_population_source, make_project_config


def _valid_config() -> ProjectConfig:
    return make_project_config(
        name="Sydney 1000-cities",
        codename="sydney-1000",
        region=RegionFromPlace(query="Sydney, Australia"),
        metric_crs=MetricCRS(id="EPSG:7856"),
        country=CountryReference(code="AU"),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )


@pytest.mark.unit
def test_codename_must_be_url_safe_slug() -> None:
    payload = _valid_config().model_dump(mode="json", by_alias=True)
    payload["codename"] = "Sydney 2024"
    with pytest.raises(ValidationError, match="codename"):
        ProjectConfig.model_validate(payload)


@pytest.mark.unit
def test_codename_accepts_generated_project_identity_format() -> None:
    payload = _valid_config().model_dump(mode="json", by_alias=True)
    payload["codename"] = "au_sydney_1000_cities_2026_prj"
    cfg = ProjectConfig.model_validate(payload)
    assert cfg.codename == "au_sydney_1000_cities_2026_prj"


@pytest.mark.unit
def test_custom_selection_requires_full_metadata() -> None:
    with pytest.raises(ValidationError, match="metadata"):
        SourceSelection(
            loader="raster_grid_loader",
            preset=None,
            params={"path": "./data/heat_2023.tif"},
        )


@pytest.mark.unit
def test_metric_crs_carries_the_exception() -> None:
    assert MetricCRS(id="EPSG:5635", accept_distortion=True).accept_distortion is True
    assert MetricCRS(id="EPSG:32628").accept_distortion is False


@pytest.mark.unit
def test_the_exception_is_written_only_when_on() -> None:
    """A project that never used it keeps the settings, and so the identities, it had."""
    off = _valid_config()
    assert off.model_dump(mode="json")["metric_crs"] == {"id": "EPSG:7856"}
    on = off.model_copy(
        update={"metric_crs": MetricCRS(id="EPSG:5635", accept_distortion=True)}
    )
    for config in (off, on):
        text = yaml.safe_dump(config.model_dump(mode="json", by_alias=True))
        assert ProjectConfig.model_validate(yaml.safe_load(text)) == config


@pytest.mark.unit
def test_source_crs_rejects_the_exception() -> None:
    with pytest.raises(ValidationError, match="accept_distortion"):
        CRSReference.model_validate({"id": "EPSG:4326", "accept_distortion": True})
