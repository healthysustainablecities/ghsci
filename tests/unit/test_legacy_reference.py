"""Legacy's reference runs and the comparison with them (``ghsci.imagery.legacy_reference``),
on the committed reference files of Las Palmas: no network."""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest

from ghsci.imagery import legacy_reference as lr
from ghsci.imagery.ee_emulation import Points
from ghsci.imagery.legacy_heat_index import SUB_INDICES, Index

pytestmark = pytest.mark.unit


def _legacy_as_index(code: str, drop_first: int = 0) -> tuple[Points, Index]:
    """Legacy's own cells of ``code`` as the replica's result would hold them: every
    layer on the cells of ``guhvi_guhvi``, less its first ``drop_first`` cells."""
    crs = lr.reference_cities()[code].crs
    path = lr.reference_dir() / f"{code}_R-A.gpkg"
    base = gpd.read_file(path, layer="guhvi_guhvi").to_crs(crs).iloc[drop_first:]
    centres = base.geometry.centroid
    keys = lr.cell_keys(centres.x, centres.y)

    def on_base(layer: str, column: str) -> np.ndarray:
        frame = gpd.read_file(path, layer=layer).to_crs(crs)
        at = dict(
            zip(
                lr.cell_keys(frame.geometry.centroid.x, frame.geometry.centroid.y),
                frame[column].to_numpy(float),
                strict=True,
            )
        )
        return np.array([at.get(key, np.nan) for key in keys])

    cells = {key: on_base(layer, raw) for key, (layer, raw) in lr.TABLES.items()}
    scores = {
        key: on_base(layer, "normalised_band") for key, (layer, _) in lr.TABLES.items()
    }
    for key in SUB_INDICES:
        cells[key] = on_base(f"guhvi_{key}", "equal_weighted_average")
    cells["guhvi"] = base["equal_weighted_average"].to_numpy(float)
    cells["guhvi_class"] = base["guhvi_class"].to_numpy(float)
    cells["land"] = np.full(len(base), 100.0)
    points = Points(centres.x.to_numpy(), centres.y.to_numpy(), crs, 1000.0)
    return points, Index(cells=cells, scores=scores, ranges={}, quintiles=None)


def test_the_seven_cities_are_listed_with_legacys_season() -> None:
    assert set(lr.reference_cities()) == {
        "lp",
        "olo",
        "wlg",
        "tll",
        "sdq",
        "cph",
        "jib",
    }
    assert lr.reference_cities()["lp"].hot_season == ("2025-05-01", "2025-09-01")
    assert lr.reference_cities()["lp"].crs == "EPSG:5635"


def test_legacy_against_itself_passes_every_outcome() -> None:
    cells, index = _legacy_as_index("lp")
    outcomes = lr.compare_heat("lp", cells, index)
    assert outcomes["guhvi"]["ccc"][0] == pytest.approx(1.0)
    assert outcomes["guhvi_class"]["exact"][0] == 100.0
    assert outcomes["class5_membership"]["decision"] == "PASS"
    assert (
        outcomes["guhvi"]["unmatched_ours"]
        == outcomes["guhvi"]["unmatched_legacy"]
        == 0
    )


def test_a_run_without_an_index_compares_its_inputs_and_says_so() -> None:
    """Without GRDI the app writes no index and no class: the inputs are still
    compared, the index and the classes are not applicable."""
    cells, index = _legacy_as_index("lp")
    for key in ("aci", "guhvi", "guhvi_class"):
        index.cells[key] = np.full_like(index.cells[key], np.nan)
    outcomes = lr.compare_heat("lp", cells, index)
    assert outcomes["lst_raw"]["decision"] == "PASS"
    for key in ("guhvi", "guhvi_class", "class5_membership"):
        assert outcomes[key]["decision"] == "n/a"


def test_unmatched_cells_are_counted_not_dropped() -> None:
    cells, index = _legacy_as_index("lp", drop_first=1)
    assert lr.compare_heat("lp", cells, index)["guhvi"]["unmatched_legacy"] == 1


def test_green_against_itself_agrees_on_every_park() -> None:
    legacy = set(
        gpd.read_file(
            lr.reference_dir() / "lp_R-A.gpkg", layer="large_public_urban_green_space"
        ).aos_id
    )
    found = lr.compare_green(
        "lp", legacy, lr.reference_dir() / "lp_R-A_lpugs_ndvi50.tif"
    )
    assert found["parks_ours_only"] == found["parks_legacy_only"] == []
    assert found["parks_both"] == sorted(legacy)
    assert found["pixel_rmse"] == 0.0
    assert found["pixel_coverage"] == 1.0


def test_the_region_and_parks_of_a_reference_city_are_in_degrees() -> None:
    region = lr.reference_region("lp")
    assert -16 < region.centroid.x < -15
    assert "aos_id" in lr.reference_parks("lp").columns


def test_a_city_without_reference_says_so(tmp_path: Path) -> None:
    assert lr.has_reference("lp")
    assert not lr.has_reference("xyz")
    assert not lr.has_reference("lp", reference_dir=tmp_path)


def test_reference_dir_follows_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "MANIFEST.json").write_text(
        '{"cities": {"xx": {"name": "X", "srid": 3857,'
        ' "hot_season": ["2025-06-01", "2025-10-01"]}}}'
    )
    monkeypatch.setenv("GHSCI_LEGACY_REFERENCE_DIR", str(tmp_path))
    assert lr.reference_dir() == tmp_path
    assert set(lr.reference_cities()) == {"xx"}
    monkeypatch.delenv("GHSCI_LEGACY_REFERENCE_DIR")
    assert "lp" in lr.reference_cities()
