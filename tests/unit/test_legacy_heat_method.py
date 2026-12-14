"""The index's method on legacy's own inputs: each reference city's per-cell scores, as
legacy's runs wrote them, through our sub-index and index arithmetic, against legacy's
own sub-indices and index at ``PARITY`` (spec §6.9, "Method checks"). Whatever sources a
route reads, this is the arithmetic both routes share."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import shapely

from ghsci.imagery.legacy_heat_index import INPUTS, SUB_INDICES, masked_mean, score
from ghsci.spatial.geo import reproject
from ghsci.testing import legacy_reference as lr

pytestmark = pytest.mark.unit

CITIES = sorted(lr.reference_cities())


def _cells(code: str) -> pd.DataFrame:
    """Every cell of legacy's index, with each input's score and each sub-index."""
    frame = lr.legacy_cells(code, "guhvi_guhvi", {})[["key"]]
    for item in INPUTS:
        table, _ = lr.TABLES[item.key]
        found = lr.legacy_cells(code, table, {"normalised_band": item.key})
        frame = frame.merge(found[["key", item.key]], on="key", how="left")
    for key in SUB_INDICES:
        found = lr.legacy_cells(code, f"guhvi_{key}", {"equal_weighted_average": key})
        frame = frame.merge(
            found[["key", key]].rename(columns={key: f"legacy_{key}"}),
            on="key",
            how="left",
        )
    return frame


def _mean(frame: pd.DataFrame, keys: list[str]) -> np.ndarray:
    parts = []
    for key in keys:
        values = frame[key].to_numpy(float)
        parts.append((values, np.isfinite(values).astype(np.float64)))
    return masked_mean(parts)[0]


def _scores(frame: pd.DataFrame, key: str) -> np.ndarray:
    """A sub-index's inputs' scores, one row each; a figure that is 0 where nobody
    lives is 0 where legacy has none (``unmask(0)``)."""
    return np.stack(
        [
            np.nan_to_num(frame[i.key].to_numpy(float), nan=0.0)
            if i.nobody_is_zero
            else frame[i.key].to_numpy(float)
            for i in INPUTS
            if i.sub_index == key
        ]
    )


def _whole(code: str, frame: pd.DataFrame) -> np.ndarray:
    """Whether each cell lies wholly in the region: there every input weighs its mask
    alone, the region's share being 1."""
    crs = lr.reference_cities()[code].crs
    region = reproject(lr.reference_region(code), src_crs="EPSG:4326", dst_crs=crs)
    west = np.array([k[0] for k in frame["key"]]) * 1000.0
    south = np.array([k[1] for k in frame["key"]]) * 1000.0
    squares = shapely.box(west, south, west + 1000.0, south + 1000.0)
    return np.asarray(shapely.area(shapely.intersection(squares, region)) > 1e6 - 1)


@pytest.mark.parametrize("code", CITIES)
def test_heat_exposure_is_its_one_input(code: str) -> None:
    frame = _cells(code)
    ours = pd.DataFrame({"key": frame["key"], "hei": _mean(frame, ["lst"])})
    found = lr.parity(code, ours, "hei")
    assert found["off"] == 0, found


@pytest.mark.parametrize("code", CITIES)
def test_adaptive_capability_inside_the_region_is_the_mean_of_its_inputs(
    code: str,
) -> None:
    """Its inputs are read on their own 1 km pixels, whole masks: inside the region
    they weigh the same, and legacy's capability is their mean to 1e-4. On a cell the
    region's edge crosses, legacy weighs the deprivation components by the region's
    share of the cell and child dependency by the buffer's, as ``index`` does; Earth
    Engine's share is approximate, so there only the bound below holds."""
    frame = _cells(code)
    whole = _whole(code, frame)
    ours = np.nanmean(_scores(frame, "aci"), axis=0)
    theirs = frame["legacy_aci"].to_numpy(float)
    has = whole & np.isfinite(theirs)
    assert has.any()
    np.testing.assert_allclose(ours[has], theirs[has], atol=lr.PARITY)


@pytest.mark.parametrize("code", CITIES)
@pytest.mark.parametrize("key", ["hsi", "aci"])
def test_a_sub_index_is_a_mask_weighted_mean_of_its_inputs(code: str, key: str) -> None:
    """Legacy weighs each input by its mask (``legacy:1945-1966``): the region's share
    of the cell, and for sensitivity's satellite and population inputs the share of
    valid pixels on the pyramid level read (``ee_emulation.block_reduce``). Legacy's
    tables hold no masks, so the check is what any such weighting gives: every cell
    lies between its inputs' least and greatest score."""
    frame = _cells(code)
    scores = _scores(frame, key)
    theirs = frame[f"legacy_{key}"].to_numpy(float)
    has = np.isfinite(theirs)
    assert has.any()
    low, high = np.nanmin(scores[:, has], axis=0), np.nanmax(scores[:, has], axis=0)
    inside = (theirs[has] >= low - lr.PARITY) & (theirs[has] <= high + lr.PARITY)
    assert inside.all(), frame.loc[has].loc[~inside, ["key", f"legacy_{key}"]]


@pytest.mark.parametrize("code", CITIES)
def test_index_from_legacys_sub_indices(code: str) -> None:
    frame = _cells(code)
    ours = pd.DataFrame(
        {
            "key": frame["key"],
            "guhvi": _mean(frame, [f"legacy_{key}" for key in SUB_INDICES]),
        }
    )
    found = lr.parity(code, ours, "guhvi")
    assert found["off"] == 0, found


@pytest.mark.parametrize("code", CITIES)
def test_a_fixed_range_input_is_scored_on_its_land_share(code: str) -> None:
    """Child dependency, SHDI and IMR are scored on 0 to 100, times the cell's land
    share (``legacy:1088-1097``)."""
    for item in INPUTS:
        if item.fixed is None:
            continue
        table, column = lr.TABLES[item.key]
        found = lr.legacy_cells(
            code,
            table,
            {column: "raw", "normalised_band": "theirs", "overlap_percentage": "land"},
        )
        found = found[np.isfinite(found["raw"].to_numpy(float))]
        ours = score(
            item.transform(found["raw"].to_numpy(float)),
            *item.fixed,
            found["land"].to_numpy(float),
        )
        np.testing.assert_allclose(
            ours, found["theirs"].to_numpy(float), atol=lr.PARITY, err_msg=item.key
        )
