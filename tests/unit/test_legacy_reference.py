"""Legacy's reference runs and the comparison with them (``ghsci.testing.legacy_reference``),
on the committed reference files of Las Palmas: no network."""

from __future__ import annotations

from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

from ghsci.imagery.ee_emulation import Points
from ghsci.imagery.legacy_heat_index import SUB_INDICES, Index
from ghsci.testing import legacy_reference as lr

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


# --- one parity rule, the owner's pass values -----------------------------------------


def _theirs(key: str) -> pd.DataFrame:
    table, column = lr.TABLES[key]
    return lr.legacy_cells("lp", table, {column: key})[["key", key]]


def test_parity_of_legacys_own_values_is_exact() -> None:
    found = lr.parity("lp", _theirs("lst"), "lst")
    assert found["n"] == 58
    assert found["off"] == found["only_ours"] == found["only_legacy"] == 0


def test_parity_counts_a_cell_only_we_have() -> None:
    grid = lr.legacy_cells("lp", "guhvi_guhvi", {})["key"]
    ours = _theirs("popv")
    lacking = sorted(set(grid) - set(ours["key"]))
    assert len(lacking) == 4
    extra = pd.DataFrame({"key": [lacking[0]], "popv": [50.0]})
    found = lr.parity("lp", pd.concat([ours, extra]), "popv")
    assert (found["off"], found["only_ours"]) == (1, 1)
    extra["popv"] = np.nan
    assert lr.parity("lp", pd.concat([ours, extra]), "popv")["off"] == 0


def test_parity_counts_a_cell_only_legacy_has() -> None:
    found = lr.parity("lp", _theirs("lst").iloc[1:], "lst")
    assert (found["off"], found["only_legacy"]) == (1, 1)


def test_parity_is_relative_above_one() -> None:
    near, far = _theirs("lst"), _theirs("lst")  # temperatures, well above 1
    near["lst"] *= 1 + 0.5e-4
    far["lst"] *= 1 + 2e-4
    assert lr.parity("lp", near, "lst")["off"] == 0
    assert lr.parity("lp", far, "lst")["off"] == 58


def test_parity_reads_a_sub_index() -> None:
    theirs = lr.legacy_cells("lp", "guhvi_hei", {"equal_weighted_average": "hei"})
    assert lr.parity("lp", theirs[["key", "hei"]], "hei")["off"] == 0


_BAD = {
    "n": 50,
    "ccc": [0.5, 0.4, 0.6],
    "bias": [-9.0, -10.0, -8.0],
    "decision": "FAIL",
}


def test_unset_outputs_are_not_judged() -> None:
    failed = lr.judge({"guhvi": _BAD, "hei": _BAD}, {"guhvi": {"ccc_min": 0.9}})
    assert failed == ["guhvi: ccc 0.5 < 0.9"]


def test_each_measure_is_judged_on_its_point_estimate() -> None:
    outcomes = {
        "guhvi": _BAD,
        "guhvi_class": {"n": 50, "kw": [0.7, 0.6, 0.8], "decision": "FAIL"},
        "class5_membership": {"n": 50, "kappa": [0.95, 0.9, 1.0], "decision": "PASS"},
    }
    values = {
        "guhvi": {"bias_max": 3.0, "ccc_min": 0.4},
        "guhvi_class": {"kw_min": 0.8},
        "class5_membership": {"kappa_min": 0.9},
    }
    assert lr.judge(outcomes, values) == [
        "guhvi: |bias| 9 > 3",
        "guhvi_class: kw 0.7 < 0.8",
    ]


def test_an_output_with_nothing_to_compare_fails_its_value() -> None:
    nothing = {"aci": {"n": 0, "decision": "n/a"}}
    assert lr.judge(nothing, {"aci": {"ccc_min": 0.9}}) == ["aci: nothing to compare"]
    assert lr.judge({}, {"aci": {"ccc_min": 0.9}}) == ["aci: nothing to compare"]


def test_an_unknown_measure_is_refused() -> None:
    with pytest.raises(ValueError, match="ccc_max"):
        lr.judge({"guhvi": _BAD}, {"guhvi": {"ccc_max": 0.9}})


def test_without_values_the_gate_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GHSCI_LEGACY_REFERENCE_DIR", str(tmp_path))
    assert lr.pass_values("legacy_open") == {}  # no file
    (tmp_path / "heat_pass_values.json").write_text(
        '{"legacy_ee": {"guhvi": {"ccc_min": 0.95}}}'
    )
    assert lr.pass_values("legacy_open") == {}
    assert lr.pass_values("legacy_ee") == {"guhvi": {"ccc_min": 0.95}}


def test_reference_dir_exists() -> None:
    from ghsci.testing import legacy_reference as moved

    assert moved._SOURCE_DIR.is_dir()  # noqa: SLF001
