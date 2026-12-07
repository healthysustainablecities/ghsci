"""The green-space section in the data preparation plan (ADR 0019)."""

from __future__ import annotations

import json
from datetime import date

import pytest
from pydantic import ValidationError

from ghsci.loaders.builtins.greenness import GreennessLoader
from ghsci.loaders.builtins.ndvi_year import NdviYearLoader
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from ghsci.orchestration.resolver.apply_resolution import (
    imagery_year,
    loader_settings_identities,
    planned_loader_classes,
)
from ghsci.settings.draft import project_config_from_stored_json
from ghsci.settings.green_space import GreenSpaceConfig
from ghsci.settings.project_config import CRSReference, ProjectConfig
from ghsci.testing import make_project_config

pytestmark = pytest.mark.unit


def test_every_project_plans_the_loader_after_open_space() -> None:
    assert GreennessLoader in planned_loader_classes(make_project_config())
    config = make_project_config().model_copy(
        update={"green_space": GreenSpaceConfig(ndvi_threshold=0.3)}
    )
    plan = planned_loader_classes(config)
    roles = [c.__loader_spec__.integration_role for c in plan]  # type: ignore[attr-defined]
    assert roles.index("greenness") > roles.index("open_space")
    assert roles.index("greenness") > roles.index("ndvi_year") > roles.index("region")
    identities = loader_settings_identities(config)
    # each setting on the loader that uses it: the scenes' on the layer
    assert identities["greenness"]["ndvi_threshold"] == 0.3
    assert identities["greenness"]["region_record_ref"] == "project_region"
    assert set(identities["greenness"]) >= {"ndvi_threshold", "region_record_ref"}
    assert not {"year", "method", "max_scene_cloud_pct"} & set(identities["greenness"])
    assert identities["ndvi_year"]["year"] == imagery_year(config.target_year)


def test_a_stored_switch_is_dropped_on_read_and_refused_in_an_import() -> None:
    stored = make_project_config().model_dump(mode="json", by_alias=True)
    stored["green_space"] = {"enabled": False, "ndvi_threshold": 0.3}

    config = project_config_from_stored_json(json.dumps(stored))

    assert config.green_space == GreenSpaceConfig(ndvi_threshold=0.3)
    assert GreennessLoader in planned_loader_classes(config)
    with pytest.raises(ValidationError, match="enabled"):
        ProjectConfig.model_validate(stored)


def test_a_project_that_names_no_method_gets_legacy_from_earth_engine() -> None:
    assert GreenSpaceConfig().method == "legacy_ee"
    params = loader_settings_identities(make_project_config())["ndvi_year"]
    assert params["method"] == "legacy_ee"


def test_the_reviewed_composite_reads_the_buffered_region_on_no_project_grid() -> None:
    config = make_project_config().model_copy(
        update={
            "green_space": GreenSpaceConfig(method="reviewed"),
            "metric_crs": CRSReference(id="EPSG:32633"),
        }
    )
    config.region.buffer_m = 1600
    params = loader_settings_identities(config)["ndvi_year"]
    assert params["method"] == "reviewed"
    assert params["acquisition_region_record_ref"] != "project_region"
    assert "metric_crs" not in params


@pytest.mark.parametrize("method", ["legacy_ee", "legacy_ee_scl"])
def test_earth_engine_methods_read_the_region_only_on_the_project_grid(
    method: str,
) -> None:
    config = make_project_config().model_copy(
        update={
            "green_space": GreenSpaceConfig(method=method),  # type: ignore[arg-type]
            "metric_crs": CRSReference(id="EPSG:32633"),
        }
    )
    config.region.buffer_m = 1600
    params = loader_settings_identities(config)["ndvi_year"]
    assert params["method"] == method
    assert params["acquisition_region_record_ref"] == REGION_SOURCE_RECORD_REF
    assert params["metric_crs"] == "EPSG:32633"


def test_an_explicit_year_is_used_as_given() -> None:
    config = make_project_config().model_copy(
        update={"green_space": GreenSpaceConfig(year=2019)}
    )
    assert loader_settings_identities(config)["ndvi_year"]["year"] == 2019


def test_imagery_year_is_the_last_complete_one() -> None:
    today = date(2026, 11, 3)
    assert imagery_year(2025, today) == 2025
    assert imagery_year(2026, today) == 2025  # 2026 has not ended
    assert imagery_year(2030, today) == 2025


def test_settings_identities_name_the_layer() -> None:
    """The layer is a role of its own in the settings identities, beside the loader
    that measures it: that is what makes a project prepared before the split read as
    out of date."""
    identities = loader_settings_identities(make_project_config())
    assert {"ndvi_year", "greenness"} <= set(identities)


def test_the_layer_is_planned_before_the_index_that_reads_it() -> None:
    plan = planned_loader_classes(make_project_config())
    assert NdviYearLoader in plan
    assert plan.index(NdviYearLoader) < plan.index(GreennessLoader)
