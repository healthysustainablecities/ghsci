"""The green-space section in the data preparation plan (ADR 0019)."""

from __future__ import annotations

from datetime import date

import pytest

from ghsci.loaders.builtins.greenness import GreennessLoader
from ghsci.orchestration.resolver.apply_resolution import (
    imagery_year,
    loader_settings_identities,
    planned_loader_classes,
)
from ghsci.settings.green_space import GreenSpaceConfig
from ghsci.settings.project_config import CRSReference
from ghsci.testing import make_project_config

pytestmark = pytest.mark.unit


def test_off_by_default_so_no_imagery_is_fetched() -> None:
    config = make_project_config()
    assert config.green_space == GreenSpaceConfig()
    assert GreennessLoader not in planned_loader_classes(config)


def test_enabled_plans_the_loader_after_open_space() -> None:
    config = make_project_config().model_copy(
        update={"green_space": GreenSpaceConfig(enabled=True, ndvi_threshold=0.3)}
    )
    plan = planned_loader_classes(config)
    roles = [c.__loader_spec__.integration_role for c in plan]  # type: ignore[attr-defined]
    assert roles.index("greenness") > roles.index("open_space")
    params = loader_settings_identities(config)["greenness"]
    assert params["ndvi_threshold"] == 0.3
    assert params["year"] == imagery_year(config.target_year)
    assert params["region_record_ref"] == "project_region"


def test_the_reviewed_composite_reads_the_buffered_region_on_no_project_grid() -> None:
    config = make_project_config().model_copy(
        update={
            "green_space": GreenSpaceConfig(enabled=True),
            "metric_crs": CRSReference(id="EPSG:32633"),
        }
    )
    config.region.buffer_m = 1600
    params = loader_settings_identities(config)["greenness"]
    assert params["method"] == "reviewed"
    assert params["acquisition_region_record_ref"] != "project_region"
    assert "metric_crs" not in params


def test_the_replica_reads_the_region_only_on_the_project_grid() -> None:
    config = make_project_config().model_copy(
        update={
            "green_space": GreenSpaceConfig(enabled=True, method="legacy_ee"),
            "metric_crs": CRSReference(id="EPSG:32633"),
        }
    )
    config.region.buffer_m = 1600
    params = loader_settings_identities(config)["greenness"]
    assert params["method"] == "legacy_ee"
    assert params["acquisition_region_record_ref"] == "project_region"
    assert params["metric_crs"] == "EPSG:32633"


def test_an_explicit_year_is_used_as_given() -> None:
    config = make_project_config().model_copy(
        update={"green_space": GreenSpaceConfig(enabled=True, year=2019)}
    )
    assert loader_settings_identities(config)["greenness"]["year"] == 2019


def test_imagery_year_is_the_last_complete_one() -> None:
    today = date(2026, 11, 3)
    assert imagery_year(2025, today) == 2025
    assert imagery_year(2026, today) == 2025  # 2026 has not ended
    assert imagery_year(2030, today) == 2025
