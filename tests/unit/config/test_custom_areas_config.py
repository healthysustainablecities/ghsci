"""The custom-areas section of ``ProjectConfig``."""

from __future__ import annotations

import pytest

from ghsci.settings import ProjectConfig
from ghsci.settings.custom_areas import CustomAreasConfig
from ghsci.testing import make_project_config

pytestmark = pytest.mark.unit


def test_unset_stays_out_of_every_dump_so_no_config_hash_moves() -> None:
    config = make_project_config()
    assert config.custom_areas is None
    assert "custom_areas" not in config.model_dump(mode="json")


def test_a_file_round_trips() -> None:
    areas = CustomAreasConfig(
        path="/uploads/districts.gpkg",
        original_filename="districts.gpkg",
        name_column="NOMBRE",
    )
    config = make_project_config().model_copy(update={"custom_areas": areas})
    dumped = config.model_dump(mode="json")
    assert dumped["custom_areas"]["name_column"] == "NOMBRE"
    assert ProjectConfig.model_validate(dumped).custom_areas == areas


@pytest.mark.parametrize("blank", ["", "\t \n"])
def test_blank_options_read_as_unset(blank: str) -> None:
    areas = CustomAreasConfig(
        path="/uploads/a.gpkg",
        name_column=blank,
        layer=blank,
        where=blank,
        source_crs=blank,
    )
    assert (areas.name_column, areas.layer, areas.where, areas.source_crs) == (
        None,
        None,
        None,
        None,
    )


def test_a_set_layer_and_where_are_kept_as_given() -> None:
    areas = CustomAreasConfig(
        path="/uploads/a.gpkg", layer="barrios", where=" kind == 'district' "
    )
    assert (areas.layer, areas.where) == ("barrios", " kind == 'district' ")
