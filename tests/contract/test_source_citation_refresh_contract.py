"""A slot's row keeps its id across applies, and its credit follows the latest
apply: heat's one ``urban_heat`` row names the configured method's datasets."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests._support.backends import open_backend, open_project

pytestmark = pytest.mark.contract


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _register(backend: Any, attribution: str) -> Any:
    return backend.source_catalog.register_or_get_source(
        slot_name="urban_heat",
        provider="derived",
        storage_type="raster",
        integration_role="custom",
        loader="urban_heat",
        upstream_version="v1",
        preset_id=None,
        citation={"title": "Heat", "attribution": attribution, "license": "CC BY 4.0"},
    )


def test_a_new_citation_refreshes_the_row_in_place(project_backend: Any) -> None:
    old = _register(project_backend, "CHELSA")
    new = _register(project_backend, "Earth Engine")
    assert new.id == old.id
    assert new.attribution == "Earth Engine"
    (row,) = [
        s for s in project_backend.source_catalog.list() if s.slot_name == "urban_heat"
    ]
    assert row.attribution == "Earth Engine"


@pytest.mark.parametrize("method", ["legacy_ee", "legacy_open"])
def test_heat_credits_follow_the_current_method(
    project_backend: Any, method: str
) -> None:
    from ghsci.catalog.attribution import read_credits
    from ghsci.orchestration.resolver.apply_provisioning import provision_apply
    from ghsci.settings.urban_heat import UrbanHeatConfig
    from ghsci.testing import make_project_config

    # the reviewed method's row, as an existing project holds it
    _register(project_backend, "CHELSA V2.1 (Karger et al.)")
    provision_apply(
        make_project_config(urban_heat=UrbanHeatConfig(method=method)),
        project_backend,
    )
    (heat,) = [
        c
        for c in read_credits(project_backend, data_generation=None)
        if c.name == "Global urban heat vulnerability index inputs"
    ]
    assert "CHELSA" not in heat.attribution and "MOD11A1" in heat.attribution
    assert ("Earth Engine" in heat.attribution) == (method == "legacy_ee")


@pytest.mark.parametrize("method", ["legacy_ee", "legacy_open"])
def test_the_season_row_credits_modis_from_the_dataset_table(
    project_backend: Any, method: str
) -> None:
    """The hot season's row names MODIS as the shared dataset table does, the
    method's own copy."""
    from ghsci.catalog.imagery_datasets import HEAT_DATASETS, HEAT_METHOD_DATASETS
    from ghsci.orchestration.resolver.apply_provisioning import provision_apply
    from ghsci.settings.urban_heat import UrbanHeatConfig
    from ghsci.testing import make_project_config

    provision_apply(
        make_project_config(urban_heat=UrbanHeatConfig(method=method)),
        project_backend,
    )
    (row,) = [
        s for s in project_backend.source_catalog.list() if s.slot_name == "heat_season"
    ]
    modis = HEAT_DATASETS[HEAT_METHOD_DATASETS[method][0]]
    assert (row.title, row.attribution, row.license) == (
        modis.title,
        modis.attribution,
        modis.licence,
    )
