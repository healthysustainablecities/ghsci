"""The custom-areas section of ``ProjectConfig``."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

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


def test_unknown_keys_are_refused() -> None:
    with pytest.raises(ValidationError):
        CustomAreasConfig.model_validate({"path": "a.gpkg", "clip": False})


def test_a_path_is_required() -> None:
    with pytest.raises(ValidationError):
        CustomAreasConfig.model_validate({"name_column": "NOMBRE"})


def test_new_fields_default_and_an_old_dict_validates() -> None:
    areas = CustomAreasConfig.model_validate({"path": "/uploads/a.gpkg"})
    assert areas.report_by_areas is False
    assert (areas.layer, areas.where, areas.source_crs) == (None, None, None)


@pytest.mark.parametrize("blank", ["", " ", "\t \n"])
def test_blank_layer_where_and_source_crs_read_as_unset(blank: str) -> None:
    areas = CustomAreasConfig(
        path="/uploads/a.gpkg", layer=blank, where=blank, source_crs=blank
    )
    assert (areas.layer, areas.where, areas.source_crs) == (None, None, None)


def test_a_set_layer_and_where_are_kept_as_given() -> None:
    areas = CustomAreasConfig(
        path="/uploads/a.gpkg", layer="barrios", where=" kind == 'district' "
    )
    assert (areas.layer, areas.where) == ("barrios", " kind == 'district' ")
