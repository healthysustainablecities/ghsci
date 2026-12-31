"""The custom-areas section in the data preparation plan (ADR 0020)."""

from __future__ import annotations

import pytest

from ghsci.api.analysis_state import compute_fingerprints
from ghsci.loaders.builtins.custom_areas import CustomAreasLoader
from ghsci.orchestration.resolver import validate_static_apply_config
from ghsci.orchestration.resolver.apply_resolution import (
    loader_settings_identities,
    planned_loader_classes,
)
from ghsci.reports.build import reports_by_areas
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.settings.project_config import CRSReference, MetricCRS
from ghsci.storage.errors import UnresolvableConfigError
from ghsci.testing import make_project_config

pytestmark = pytest.mark.unit


def _with_areas(path: str = "/uploads/areas.gpkg", **fields: str) -> object:
    return make_project_config().model_copy(
        update={"custom_areas": CustomAreasConfig(path=path, **fields)}
    )


def test_unset_keeps_the_loader_out_of_the_plan() -> None:
    assert CustomAreasLoader not in planned_loader_classes(make_project_config())


def test_a_file_plans_the_loader_after_the_region() -> None:
    """Also with no transit feeds: the GTFS block ends the chain's shaping early then,
    so a block written after it would silently never run."""
    config = _with_areas()
    assert not config.sources.gtfs  # type: ignore[attr-defined]
    plan = planned_loader_classes(config)  # type: ignore[arg-type]
    roles = [c.__loader_spec__.integration_role for c in plan]  # type: ignore[attr-defined]
    assert roles.index("custom_areas") > roles.index("region")


def test_the_freshness_path_resolves_without_a_project_database() -> None:
    """Its stand-in ids must include the feature type, or every poll raises."""
    params = loader_settings_identities(_with_areas(name_column="barrio"))[  # type: ignore[arg-type]
        "custom_areas"
    ]
    assert params["name_column"] == "barrio"
    assert params["source_path"] == "/uploads/areas.gpkg"


def test_the_file_identifies_the_step() -> None:
    identity = loader_settings_identities
    assert (
        identity(_with_areas("/uploads/a.gpkg"))["custom_areas"]  # type: ignore[arg-type]
        != identity(_with_areas("/uploads/b.gpkg"))["custom_areas"]  # type: ignore[arg-type]
    )


def test_own_areas_without_a_file_yet_change_nothing() -> None:
    """Chosen but unfinished: only the start of a run refuses it."""
    without = make_project_config()
    unfinished = without.model_copy(
        update={"custom_areas": CustomAreasConfig(report_by_areas=True)}
    )
    assert unfinished.own_areas is None
    assert not reports_by_areas(unfinished)
    assert compute_fingerprints(unfinished) == compute_fingerprints(without)


def test_a_planar_methodology_asks_for_the_planar_area() -> None:
    config = _with_areas().model_copy(  # type: ignore[attr-defined]
        update={
            "methodology": "legacy_v4_16",
            "metric_crs": MetricCRS(id="EPSG:5635"),
        }
    )
    params = loader_settings_identities(config)["custom_areas"]
    assert params["planar_area"] is True
    assert params["metric_crs"] == "EPSG:5635"

    plain = config.model_copy(update={"methodology": "legacy_v0"})
    assert "planar_area" not in loader_settings_identities(plain)["custom_areas"]


def test_overlap_widths_are_measured_in_the_projects_metric_crs() -> None:
    """Under every methodology, as the preview measures them."""
    config = _with_areas().model_copy(  # type: ignore[attr-defined]
        update={"methodology": "legacy_v0", "metric_crs": MetricCRS(id="EPSG:5635")}
    )
    assert loader_settings_identities(config)["custom_areas"]["metric_crs"] == (
        "EPSG:5635"
    )
    unset = config.model_copy(update={"metric_crs": None})
    assert loader_settings_identities(unset)["custom_areas"]["metric_crs"] is None


def test_source_crs_for_falls_back_to_the_project_then_wgs84() -> None:
    from ghsci.settings.project_config import source_crs_for

    project = CRSReference(id="EPSG:3857")
    assert source_crs_for("EPSG:25830", project) == "EPSG:25830"
    assert source_crs_for(None, project) == "EPSG:3857"
    assert source_crs_for("", project) == "EPSG:3857"
    assert source_crs_for(None, None) == "EPSG:4326"


def test_a_shapefile_is_refused_at_the_section_that_supplied_it() -> None:
    with pytest.raises(UnresolvableConfigError) as refused:
        validate_static_apply_config(_with_areas("/uploads/areas.shp"))  # type: ignore[arg-type]
    assert refused.value.context["error_code"] == "custom_areas_source_invalid"


def test_population_border_cells_follows_the_methodology() -> None:
    """The loader stores people shares under the GHSCI method only; it reads the
    raster from the grid's run, so no population params are passed."""
    config = _with_areas()
    shared = loader_settings_identities(config)["custom_areas"]  # type: ignore[arg-type]
    assert shared["population_border_cells"] == "share"
    assert "population" not in shared

    legacy = config.model_copy(update={"methodology": "legacy_v4_16"})  # type: ignore[attr-defined]
    params = loader_settings_identities(legacy)["custom_areas"]
    assert params["population_border_cells"] == "whole"


def test_canonical_params_carry_file_options_and_the_project_source_crs() -> None:
    config = _with_areas(layer="barrios", where="a > 1")
    params = loader_settings_identities(config)["custom_areas"]  # type: ignore[arg-type]
    assert (params["layer"], params["where"]) == ("barrios", "a > 1")
    assert params["source_crs"] == "EPSG:4326"
    assert "report_by_areas" not in params

    project = config.model_copy(  # type: ignore[attr-defined]
        update={"default_source_crs": CRSReference(id="EPSG:3857")}
    )
    assert loader_settings_identities(project)["custom_areas"]["source_crs"] == (
        "EPSG:3857"
    )
    explicit = _with_areas(source_crs="EPSG:25830").model_copy(  # type: ignore[attr-defined]
        update={"default_source_crs": CRSReference(id="EPSG:3857")}
    )
    assert loader_settings_identities(explicit)["custom_areas"]["source_crs"] == (
        "EPSG:25830"
    )


def test_an_empty_region_source_crs_reads_like_an_absent_one() -> None:
    """The run and the preview read a region file through one rule: an empty
    ``source_crs`` falls back to the project default, then EPSG:4326."""
    from ghsci.orchestration.resolver.source_canonicalization import _region_file_spec
    from ghsci.settings.region import RegionFromFile

    config = make_project_config().model_copy(
        update={"region": RegionFromFile(path="/uploads/region.gpkg", source_crs="")}
    )
    assert _region_file_spec(config)["source_crs"] == "EPSG:4326"
    project = config.model_copy(
        update={"default_source_crs": CRSReference(id="EPSG:3857")}
    )
    assert _region_file_spec(project)["source_crs"] == "EPSG:3857"
