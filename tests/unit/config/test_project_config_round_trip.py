"""Tier 2 — ``ProjectConfig`` Pydantic round-trip + strict-mode rejection."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.settings import (
    CountryReference,
    CRSReference,
    DatasetMetadata,
    ProjectConfig,
    ProjectSources,
    RegionFromFile,
    RegionFromGeoJSON,
    RegionFromPlace,
    RegionFromWKT,
    SourceSelection,
)


def _valid_config() -> ProjectConfig:
    return ProjectConfig(
        name="Sydney 1000-cities",
        codename="sydney-1000",
        region=RegionFromPlace(query="Sydney, Australia"),
        metric_crs=CRSReference(id="EPSG:7856"),
        target_year=2024,
        country=CountryReference(code="AU"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"year": 2020},
            ),
        ),
    )


@pytest.mark.unit
def test_round_trip_via_json_is_lossless() -> None:
    cfg = _valid_config()
    payload = cfg.model_dump_json(by_alias=True)
    rebuilt = ProjectConfig.model_validate_json(payload)
    assert rebuilt == cfg


@pytest.mark.unit
@pytest.mark.parametrize(
    "region",
    [
        RegionFromWKT(wkt="POLYGON((0 0,1 0,1 1,0 1,0 0))"),
        RegionFromGeoJSON(
            geojson={
                "type": "Polygon",
                "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
            }
        ),
    ],
)
def test_wkt_and_geojson_regions_round_trip_via_json(region: object) -> None:
    cfg = _valid_config().model_copy(update={"region": region})
    payload = cfg.model_dump_json(by_alias=True)
    rebuilt = ProjectConfig.model_validate_json(payload)
    assert rebuilt == cfg


@pytest.mark.unit
def test_file_region_source_crs_and_project_default_source_crs_round_trip_via_json() -> (
    None
):
    cfg = _valid_config().model_copy(
        update={
            "region": RegionFromFile(path="/data/region.gpkg", source_crs="EPSG:3857"),
            "default_source_crs": CRSReference(id="EPSG:25830"),
        }
    )
    payload = cfg.model_dump_json(by_alias=True)
    rebuilt = ProjectConfig.model_validate_json(payload)
    assert rebuilt == cfg


@pytest.mark.unit
def test_strict_mode_rejects_unknown_top_level_field() -> None:
    payload = _valid_config().model_dump(mode="json", by_alias=True)
    payload["unexpected_key"] = "boom"
    with pytest.raises(ValidationError) as exc:
        ProjectConfig.model_validate(payload)
    assert "extra_forbidden" in str(exc.value)


@pytest.mark.unit
def test_codename_must_be_url_safe_slug() -> None:
    payload = _valid_config().model_dump(mode="json", by_alias=True)
    payload["codename"] = "Sydney 2024"
    with pytest.raises(ValidationError, match="codename"):
        ProjectConfig.model_validate(payload)


@pytest.mark.unit
def test_metadata_only_required_when_preset_absent() -> None:
    # bundled selection: metadata-less is fine.
    SourceSelection(loader="ghs_pop_loader", preset="ghs_pop_2023a")


@pytest.mark.unit
def test_custom_selection_requires_full_metadata() -> None:
    with pytest.raises(ValidationError, match="metadata"):
        SourceSelection(
            loader="custom_geotiff_loader",
            preset=None,
            params={"path": "./data/heat_2023.tif"},
        )


@pytest.mark.unit
def test_custom_selection_with_metadata_validates() -> None:
    selection = SourceSelection(
        loader="custom_geotiff_loader",
        preset=None,
        params={"path": "./data/heat_2023.tif"},
        metadata=DatasetMetadata(
            title="City heat-island index (2023)",
            citations=["City Environmental Agency, Heat Island Mapping, 2023."],
            attribution="City Environmental Agency",
            license="CC-BY-4.0",
        ),
    )
    assert selection.metadata is not None
    assert selection.metadata.license == "CC-BY-4.0"
